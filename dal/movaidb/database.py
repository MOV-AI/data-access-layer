"""
   Copyright (C) Mov.ai  - All Rights Reserved
   Unauthorized copying of this file, via any medium is strictly prohibited
   Proprietary and confidential

   Developers:
   - Manuel Silva (manuel.silva@mov.ai) - 2020
   - Tiago Paulino (tiago@mov.ai) - 2020
   - Moawiya Mograbi (moawiya@mov.ai) - 2022
"""

import fnmatch
import asyncio
import pickle
import warnings
from os import getenv, path
from re import split
from typing import Any, Dict, Generator, List, Literal, Optional, Protocol, Tuple, Union

import aioredis
import dal
import redis
import random
from redis.client import Pipeline
from redis.connection import Connection

from dal.classes import Singleton
from movai_core_shared.exceptions import InvalidStructure
from movai_core_shared.logger import Log
from .db_schema import DBSchema
from .subscription import keep_subscribed

StrOrDictRecursive = Union[str, None, Dict[str, "StrOrDictRecursive"]]
DB_CONNECT_RETRIES = 3
DB_CONNECT_BASE_DELAY = 0.1
REDIS_WRITE_BUFFER = 64 * 1024 * 1024

LOGGER = Log.get_logger("dal.mov.ai")


dal_directory = path.dirname(dal.__file__)


def redis_value_size(value: Any) -> int:
    """Best-effort byte size for Redis write diagnostics."""
    if isinstance(value, bytes):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    try:
        return len(pickle.dumps(value))
    except Exception:
        return 0


# Keys Redis goes through in each SCAN request
SCAN_COUNT = 10000


def is_exact_key(pattern: str) -> bool:
    """Return True if a key pattern only matches the key with the same name."""
    # special characters of the Redis and fnmatch glob patterns
    return not any(char in pattern for char in "*?[\\")


def longest_common_prefix(strings: List[str]) -> str:
    """
    Finds the longest common prefix string amongst an array of strings.

    Args:
        strings (list of str): A list of strings to evaluate.

    Returns:
        str: The longest common prefix shared among all strings in the list.
             If the list is empty, returns an empty string. If no common prefix
             exists, returns an empty string.

    Example:
        >>> longest_common_prefix(["flower", "flow", "flight"])
        'fl'
        >>> longest_common_prefix(["dog", "racecar", "car"])
        ''
        >>> longest_common_prefix([])
        ''
    """
    if len(strings) == 0:
        return ""
    for char_index in range(len(strings[0])):
        current_char = strings[0][char_index]
        for string_index in range(len(strings)):
            if (
                char_index == len(strings[string_index])
                or strings[string_index][char_index] != current_char
            ):
                return strings[0][0:char_index]
    return strings[0]


class Subscriber(Protocol):
    def __call__(self, data: dict, deleted: bool) -> None:
        """Expected signature for subscriber functions.

        data: Info about the key that was changed. The format is
              the same as the one returned by `search_by_args` and
              other similar MovaiDB methods.
        deleted: True if the key was deleted, False if it was updated.
        """


class SubscribeManager(metaclass=Singleton):
    _key_map = {}

    @classmethod
    def register_sub(cls, key):
        cls._key_map[key] = None

    @classmethod
    def unregister_sub(cls, key):
        del cls._key_map[key]

    @classmethod
    def is_registered(cls, key):
        return key in cls._key_map


class AioRedisClient(metaclass=Singleton):
    """
    A Singleton class implementing AioRedis API.
    """

    _databases = {}
    loop = asyncio.get_event_loop()

    @classmethod
    def _register_databases(cls):
        if not cls._databases:
            cls._databases = {
                "db_slave": {
                    "name": "db_slave",
                    "host": MovaiDB.REDIS_SLAVE_HOST,
                    "port": MovaiDB.REDIS_SLAVE_PORT,
                    "mode": None,
                    "enabled": True,
                },
                "db_local": {
                    "name": "db_local",
                    "host": MovaiDB.REDIS_LOCAL_HOST,
                    "port": MovaiDB.REDIS_LOCAL_PORT,
                    "mode": None,
                    "enabled": True,
                },
                "slave_pubsub": {
                    "name": "slave_pubsub",
                    "host": MovaiDB.REDIS_SLAVE_HOST,
                    "port": MovaiDB.REDIS_SLAVE_PORT,
                    "mode": "SUB",
                    "enabled": True,
                },
                "local_pubsub": {
                    "name": "local_pubsub",
                    "host": MovaiDB.REDIS_LOCAL_HOST,
                    "port": MovaiDB.REDIS_LOCAL_PORT,
                    "mode": "SUB",
                    "enabled": True,
                },
                "db_global": {
                    "name": "db_global",
                    "host": MovaiDB.REDIS_MASTER_HOST,
                    "port": MovaiDB.REDIS_MASTER_PORT,
                    "mode": None,
                    "enabled": False,
                },
            }

    async def shutdown(self):
        """shutdown connections"""
        for conn, _ in type(self)._databases.items():
            if getattr(self, conn) is not None:
                getattr(self, conn).close()
        tasks = [
            getattr(self, db_name).wait_closed()
            for db_name in type(self)._databases.keys()
            if getattr(self, db_name) is not None
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    @classmethod
    async def get_client(cls):
        """will return class singleton instance

        Returns:
            AioRedisClient: object of class AioRedisClient
        """
        cls._register_databases()
        instance = cls()
        await instance._init_databases()
        return instance

    @staticmethod
    async def execute_with_timeout(client: aioredis.Redis, command: str, *args) -> Any:
        """Runs a command, giving up when Redis does not answer in REDIS_SOCKET_TIMEOUT.

        The connection is closed then, so the pool does not give it to the next command. The
        command may still have run in Redis, its reply is lost.

        Args:
            client (aioredis.Redis): A client of this class, such as db_local.
            command (str): The Redis command.
            args: The arguments of the command.

        Returns:
            Any: The reply of Redis.

        Raises:
            asyncio.TimeoutError: If Redis does not answer in time.
        """
        pool = client.connection
        conn = await asyncio.wait_for(pool.acquire(), MovaiDB.REDIS_SOCKET_TIMEOUT)
        try:
            return await asyncio.wait_for(
                conn.execute(command, *args), MovaiDB.REDIS_SOCKET_TIMEOUT
            )
        except (asyncio.TimeoutError, asyncio.CancelledError):
            conn.close()
            raise
        finally:
            if not pool.closed:
                pool.release(conn)

    async def create_redis_pool_with_retry(self, address, retries=3):
        """Create a Redis connection pool with retry logic.
        Args:
            address (tuple): Redis server address as a tuple (host, port).
            retries (int, optional): Number of retry attempts. Defaults to 3.

        Returns:
            aioredis.ConnectionsPool: An instance of the Redis connection pool.
        """

        for attempt in range(retries):
            try:
                return await aioredis.create_redis_pool(
                    address,
                    minsize=2,
                    maxsize=100,
                    timeout=1,
                    pool_cls=aioredis.ConnectionsPool,
                )

            except Exception as e:
                if attempt == retries - 1:
                    raise

                # exponential backoff + jitter
                delay = DB_CONNECT_BASE_DELAY * (2**attempt)
                delay += random.uniform(0, delay * 0.5)

                LOGGER.warning(
                    f"Redis init failed (attempt {attempt+1}/{retries}), retrying in {delay:.2f}s: {e}"
                )

                await asyncio.sleep(delay)

    async def _init_databases(self):
        """will initialize connection pools"""

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=DeprecationWarning)
            for conn_name, conn_config in type(self)._databases.items():
                conn_enabled = conn_config.get("enabled", False)
                _conn = None
                if conn_enabled:
                    _conn = getattr(self, conn_name, None)
                    if not _conn or _conn.closed:
                        try:
                            address = (conn_config["host"], conn_config["port"])
                            if conn_config.get("mode") == "SUB":
                                _conn = await aioredis.create_pool(
                                    address,
                                    minsize=1,
                                    maxsize=100,
                                    pool_cls=aioredis.ConnectionsPool,
                                )
                            else:
                                _conn = await self.create_redis_pool_with_retry(
                                    address, retries=DB_CONNECT_RETRIES
                                )

                        except Exception as e:
                            LOGGER.error(e, exc_info=True)
                            raise e
                setattr(self, conn_name, _conn)

    @classmethod
    def enable_db(cls, db_name):
        """will enable the given db name

        Args:
            db_name (str): database name
        """
        cls._register_databases()
        cls._databases[db_name]["enabled"] = True


class Redis(metaclass=Singleton):
    """
    A Singleton class implementing Redis API.
    """

    def __init__(self):
        self.master_pool = redis.ConnectionPool(
            connection_class=Connection,
            host=MovaiDB.REDIS_MASTER_HOST,
            port=MovaiDB.REDIS_MASTER_PORT,
            db=0,
            socket_timeout=MovaiDB.REDIS_SOCKET_TIMEOUT,
        )
        self.slave_pool = redis.ConnectionPool(
            connection_class=Connection,
            host=MovaiDB.REDIS_SLAVE_HOST,
            port=MovaiDB.REDIS_SLAVE_PORT,
            db=0,
            socket_timeout=MovaiDB.REDIS_SOCKET_TIMEOUT,
        )
        self.local_pool = redis.ConnectionPool(
            connection_class=Connection,
            host=MovaiDB.REDIS_LOCAL_HOST,
            port=MovaiDB.REDIS_LOCAL_PORT,
            db=0,
            socket_timeout=MovaiDB.REDIS_SOCKET_TIMEOUT,
        )

        self.thread = None
        # clients are thread safe and share the pools, so one of each is created
        self._db_global: Optional[redis.Redis] = None
        self._db_slave: Optional[redis.Redis] = None
        self._db_local: Optional[redis.Redis] = None

    @property
    def db_global(self) -> redis.Redis:
        if self._db_global is None:
            self._db_global = redis.Redis(connection_pool=self.master_pool, decode_responses=False)
        return self._db_global

    @property
    def db_slave(self) -> redis.Redis:
        if self._db_slave is None:
            self._db_slave = redis.Redis(connection_pool=self.slave_pool, decode_responses=False)
        return self._db_slave

    @property
    def db_local(self) -> redis.Redis:
        if self._db_local is None:
            self._db_local = redis.Redis(connection_pool=self.local_pool, decode_responses=False)
        return self._db_local

    @property
    def slave_pubsub(self) -> redis.client.PubSub:
        return self.db_slave.pubsub()

    def local_pubsub(self) -> redis.client.PubSub:
        return self.db_local.pubsub()


class MovaiDB:
    """Main MovaiDB"""

    REDIS_MASTER_HOST = getenv("REDIS_MASTER_HOST", "redis-master")
    REDIS_MASTER_PORT = int(getenv("REDIS_MASTER_PORT", 6379))
    REDIS_SLAVE_PORT = int(getenv("REDIS_SLAVE_PORT", REDIS_MASTER_PORT))
    REDIS_LOCAL_HOST = getenv("REDIS_LOCAL_HOST", "redis-local")
    REDIS_LOCAL_PORT = int(getenv("REDIS_LOCAL_PORT", 6379))
    REDIS_SLAVE_HOST = getenv("REDIS_SLAVE_HOST", REDIS_MASTER_HOST)
    # Seconds to wait for Redis, to connect and for each reply
    REDIS_SOCKET_TIMEOUT = float(getenv("REDIS_SOCKET_TIMEOUT", 30))
    DB_SCHEMA = DBSchema()
    _API_STAR = None

    def __init__(
        self,
        db: str = "global",
        _api_version: str = "latest",
        *,
        loop=None,
        databases=None,
    ) -> None:
        # TODO this results in different classes being used
        # some from redis, some from aioredis - which is deprecated
        self.movaidb = databases or Redis()

        self._db = db
        if db == "global":
            self.db_read: redis.Redis = self.movaidb.db_slave
            self.db_write: redis.Redis = self.movaidb.db_global
        else:
            self.db_read: redis.Redis = self.movaidb.db_local
            self.db_write: redis.Redis = self.movaidb.db_local
        self._pubsub = None

        if _api_version == "latest":
            self.api_struct = self.DB_SCHEMA.get_api()
        else:
            # we then need to get this from database!!!!
            self.api_struct = self.DB_SCHEMA.get_api()
        # derived from the schema, which does not change, so computed once
        if MovaiDB._API_STAR is None:
            MovaiDB._API_STAR = self.template_to_star(self.api_struct)
        self.api_star = MovaiDB._API_STAR

        self._loop = loop
        if not self._loop:
            try:
                self._loop = asyncio.get_event_loop()
            except Exception:
                # no event loop in this thread, one is created when first needed, see loop
                self._loop = None

        self._background_tasks = set()

    @property
    def pubsub(self) -> redis.client.PubSub:
        """Created when first needed"""
        if self._pubsub is None:
            if self._db == "global":
                self._pubsub = self.movaidb.slave_pubsub
            else:
                self._pubsub = self.movaidb.local_pubsub
        return self._pubsub

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """The event loop of the asynchronous operations"""
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop

    @loop.setter
    def loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def validate_file_write(self, key, value):
        payload_size = redis_value_size(value)
        required_memory = payload_size + REDIS_WRITE_BUFFER

        memory = self.db_write.info("memory")
        maxmemory = memory.get("maxmemory", 0)
        used_memory = memory.get("used_memory", 0)

        available_memory = maxmemory - used_memory

        if required_memory > available_memory:
            raise Exception(
                f"Cannot write key '{key}': payload size {payload_size} bytes exceeds available memory {available_memory} bytes."
            )

    def search(self, _input: dict) -> list:
        """
        Search redis for a certain structure, returns a list of matching
        keys Meant to be used by other functions in this class
        """
        patterns = [k for k, _, _ in self.dict_to_keys(_input)]
        if not patterns:
            return []

        if all(is_exact_key(pattern) for pattern in patterns):
            # the keys are known, so check which exist instead of scanning the whole database
            pipe = self.db_read.pipeline(transaction=False)
            for pattern in patterns:
                pipe.exists(pattern)
            keys = [key for key, exists in zip(patterns, pipe.execute()) if exists]
            keys.sort(key=str.lower)
            return keys

        # often patterns are very similar, looking for different keys
        # of the same object. Instead of searching Redis for each pattern,
        # we can optimize the search by searching once for a common prefix,
        # and then filtering the results in Python.
        prefix = longest_common_prefix(patterns) + "*"
        keys = list()
        found = self.find_keys(prefix)
        for pattern in patterns:
            keys.extend(fnmatch.filter(found, pattern))
        keys.sort(key=str.lower)

        return keys

    def find(self, _input: dict) -> Dict[str, Any]:
        """
        Search redis for a certain structure, returns a dict
        with matching result
        """
        keys_list = self.search(_input)
        return self.keys_to_dict([(key, "") for key in keys_list])

    @classmethod
    def generate_search_wild_key(
        cls, _input: Dict[str, Any], only_pattern: bool, symbol: str = ":", scan_key: str = ""
    ) -> str:
        for key, value in _input.items():
            if isinstance(value, dict):
                scan_key += key + symbol
                symbol = ":" if symbol == "," else ","
                scan_key = cls.generate_search_wild_key(value, only_pattern, symbol, scan_key)
            else:
                if only_pattern:
                    scan_key += key
                    continue
                if value == "*":
                    scan_key += key + value
                elif value == "**":
                    scan_key += key + symbol + "*"
                else:
                    scan_key += key + ":" + value
        return scan_key

    def search_wild(self, _input: dict, only_pattern=False) -> Union[str, List[str]]:
        """
        Accepts a not full structure to search and returns a
        list of matching keys
        """
        scan_key = self.generate_search_wild_key(_input, only_pattern=only_pattern)
        if only_pattern:
            return scan_key

        # get db keys that match scan_key
        keys = self.find_keys(scan_key)
        keys.sort(key=str.lower)
        return keys

    def find_keys(self, pattern: str) -> List[str]:
        """
        Return the keys that match a pattern, in no particular order.

        Redis has to go through every key of the database to find them. SCAN does it in
        slices of SCAN_COUNT keys, so other clients are not blocked for the whole database
        like with KEYS, with fewer requests than slices of 1000 keys.
        """
        return [key.decode("utf-8") for key in self.db_read.scan_iter(pattern, count=SCAN_COUNT)]

    def get2(self, _input: dict) -> Dict[str, Any]:
        keys = self.search_wild(_input)
        scan_values = [(keys[idx], "") for idx, _ in enumerate(keys)]
        return self.keys_to_dict(scan_values)

    def get_value(self, _input: dict, search=True) -> Any:
        if search:  # value might be on the key so we need a search
            keys = self.search(_input)
        else:
            keys = [self.dict_to_keys(_input)[0][0]]

        for key in keys:
            if key[-1] != ":":  # value is in key
                return key.rsplit(":", 1)[-1]
            value = self.db_read.get(key)
            if value:
                value = self.decode_value(value)
            return value

    def decode_value(self, _value):
        """Decodes a value from redis"""
        try:
            decoded_value = _value.decode("utf-8")
        except UnicodeDecodeError:
            try:
                decoded_value = pickle.loads(_value)
            except Exception:
                return _value
        return decoded_value

    def get(self, _input: dict) -> Dict[str, Any]:
        """
        Receives a full or partial dict and returns the values
        matching in the DB

        Returns:
            dict
        """
        keys: Union[str, List[str]]
        try:
            keys = self.search(_input)
        except:
            keys = self.search_wild(_input)

        return self.get_from_keys(keys)

    def get_from_keys(self, keys: List[str]) -> Dict[str, Any]:
        """
        Returns the values of keys that were already found, in the same format as get

        Returns:
            dict
        """
        values = self.read_keys(self.db_read, keys)
        kv = list()
        for key in keys:
            command, value = values[key]
            if command == "get":
                if value:
                    kv.append((key, self.decode_value(value)))
                elif value is None:
                    # a key that does not exist reads as an empty hash
                    kv.append((key, {}))
                # an empty string is not read
            elif command == "hgetall":
                try:
                    kv.append((key, self.sort_dict(self.decode_hash(value))))
                except Exception:
                    pass
            elif command == "lrange":
                try:
                    kv.append((key, self.decode_list(value)))
                except Exception:
                    pass

        return self.keys_to_dict(kv)

    @staticmethod
    def read_keys(conn: redis.Redis, keys: List[str]) -> Dict[str, Tuple[Optional[str], Any]]:
        """
        Read the values of keys of any type with a connection, with one pipeline per command.

        Returns:
            dict: for each key, the command that read it ("get", "hgetall" or "lrange")
                and its result, or (None, None) if none of them could read it.
        """
        values: Dict[str, Tuple[Optional[str], Any]] = {}
        pending = list(keys)
        for command, args in (("get", ()), ("hgetall", ()), ("lrange", (0, -1))):
            if not pending:
                break

            pipe = conn.pipeline(transaction=False)
            for key in pending:
                getattr(pipe, command)(key, *args)

            retry = []
            for key, result in zip(pending, pipe.execute(raise_on_error=False)):
                if isinstance(result, redis.exceptions.ResponseError):
                    # the key holds another type, read it with the next command
                    retry.append(key)
                else:
                    values[key] = (command, result)
            pending = retry

        for key in pending:
            values[key] = (None, None)

        return values

    def set(
        self,
        _input: dict,
        pickl: bool = True,
        pipe=None,
        ex=None,
        px=None,
        nx=False,
        xx=False,
        validate=True,  # TODO: remove unused parameter
    ) -> None:
        """Set key values in database, always using a Redis pipeline.

        Args:
            _input (dict): The input dict to be saved in the database.
            pickl (bool, optional): Whether to pickle values before saving. Defaults to True.
            pipe (Pipeline, optional): Redis pipeline to use for the operation. Defaults to None.
            ex (int, optional): Expiration time in seconds. Defaults to None.
            px (int, optional): Expiration time in milliseconds. Defaults to None.
            nx (bool, optional): Only set the key if it does not already exist. Defaults to False.
            xx (bool, optional): Only set the key if it already exists. Defaults to False.

        """

        # here we validate our dict and get the keys
        kvs = self.dict_to_keys(_input)

        db_set = pipe if isinstance(pipe, Pipeline) else self.db_write.pipeline()
        # Save each key value in redis according to template value type
        for key, value, source in kvs:
            if source == "file":
                # For files, validate if file size is within Redis limits before writing
                self.validate_file_write(key, value)

                if pickl:
                    value = pickle.dumps(value)

                try:
                    # The file may still not fit in Redis, even if it passed validation
                    # as there is some object and allocation overhead.
                    # If the write fails (due to noneviction policy), an OOM error is raised.

                    # Pipeline errors include the full command in redis-py 3.x.
                    # For large values, formatting that error can exhaust the
                    # backend memory when Redis uses the noeviction policy.
                    self.db_write.set(key, value, ex=ex, px=px, nx=nx, xx=xx)
                except Exception as error:
                    LOGGER.error(
                        "Redis file write failed for key '%s' (%s bytes) with error: %s",
                        key,
                        redis_value_size(value),
                        error,
                    )
                    raise
                continue

            if pickl and source not in ["hash", "list"]:
                value = pickle.dumps(value)
            try:
                if source[0] == "&":
                    # value is in key, need to rename if exists
                    search_dict = self.update_dict(self.keys_to_dict([(key, "")]), "*")
                    previous_key = self.search(search_dict)
                    if not previous_key:
                        db_set.set(key, value, ex=ex, px=px, nx=nx, xx=xx)
                    elif len(previous_key) == 1:
                        db_set.rename(previous_key[0], key)
                    else:
                        print("More that 1 key in Redis for the same structure value")
                else:
                    if source == "hash":
                        assert isinstance(value, dict)
                        value = {hkey: pickle.dumps(hval) for hkey, hval in value.items()}
                        if value:
                            db_set.delete(key)
                            db_set.hmset(key, value)
                    elif source == "list":
                        assert isinstance(value, list)
                        for lval in value:
                            if pickl:
                                lval = pickle.dumps(lval)
                            db_set.rpush(key, lval)
                    else:
                        db_set.set(key, value, ex=ex, px=px, nx=nx, xx=xx)
            except Exception as e:
                LOGGER.error("Something went wrong while saving this in Redis: %s", e)

        if not isinstance(pipe, Pipeline):
            db_set.execute()

    def delete(self, _input: dict, pipe=None) -> Optional[int]:
        """
        deletes _input
        Returns:
            number of deleted entries.
        """
        db_del = pipe if isinstance(pipe, Pipeline) else self.db_write

        keys = list()
        for key, _, _ in self.dict_to_keys(_input):
            keys.append(key)

        if not keys:
            return 0

        res = db_del.delete(*keys)
        # if we're using a Redis pipeline, we won't get
        # the result until it is executed
        return res if isinstance(res, int) else None

    def unsafe_delete(self, _input: dict, pipe=None) -> Optional[int]:
        """
        deletes _input
        Returns:
            number of deleted entries.
        """
        keys: Union[str, List[str]]

        db_del = pipe if isinstance(pipe, Pipeline) else self.db_write
        try:
            keys = self.search(_input)
        except:
            keys = self.search_wild(_input)

        if not keys:
            return 0

        res = db_del.delete(*keys)
        # if we're using a Redis pipeline, we won't get
        # the result until it is executed
        return res if isinstance(res, int) else None

    def exists(self, _input: dict) -> bool:
        """
        assumes it get one or more full keys, no * allowed here
        """
        keys = [key for key, _, _ in self.dict_to_keys(_input)]
        if not keys:
            raise Exception("Invalid input")
        if self.db_read.exists(*keys) == len(keys):
            return True

        return False

    def rename(self, old_input: dict, new_input: dict) -> bool:
        """Receives two dicts with same struct to replace one with the other"""
        keys = list()
        try:
            old_keys = self.dict_to_keys(old_input)
            new_keys = self.dict_to_keys(new_input)
            # problems of mismatch here if we send large dicts due strange
            # things in sort?, for now is used for single dicts,
            # needs more testing
            for (old_key, _, _), (new_key, _, _) in zip(old_keys, new_keys):
                keys.append((old_key, new_key))

        except Exception as e:
            # TODO add log
            raise InvalidStructure("Invalid rename: %s" % e)

        for old, new in keys:
            self.db_write.rename(old, new)

        return True  # need also local

    # =================== CHECK  SUBSCRIBERS  ===================================
    def check_registration(self, key: str):
        return SubscribeManager().is_registered(key)

    # ===================  SUBSCRIBERS  ===================================
    async def subscribe_channel(self, _input: dict, function, port_name: str, node_name: str):
        """Subscribes to a specific channel"""
        for elem in self.dict_to_keys(_input):
            key, _, _ = elem
            task = self.loop.create_task(
                self.task_subscriber(key + "*", function, port_name, node_name)
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    async def subscribe(self, _input: dict, function):
        """Subscribes to a KeySpace event"""
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=DeprecationWarning)

            for elem in self.dict_to_keys(_input):
                key, _, _ = elem
                task = self.loop.create_task(
                    self.task_subscriber("__keyspace@*__:%s" % key, function)
                )
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def task_subscriber(
        self, key: str, callback, port_name: Optional[str] = None, node_name: Optional[str] = None
    ) -> None:
        """Calls a callback every time it gets a message, subscribing again when the
        subscription is lost, until cancelled or the pool is closed."""
        registered = node_name + port_name if port_name and node_name else None

        def on_subscribed():
            if registered:
                SubscribeManager().register_sub(registered)

        try:
            await keep_subscribed(
                self.pubsub, key, callback, after_subscribe=on_subscribed, encoding="utf-8"
            )
        finally:
            # Delete from cache the subscribed key
            if registered and SubscribeManager().is_registered(registered):
                SubscribeManager().unregister_sub(registered)

    # ===================  List and Hashes  ===============================
    def lpush(self, _input: dict, pickl: bool = True):
        """Push a value to the left of a Redis list"""
        kvs = self.dict_to_keys(_input)
        for key, value, _ in kvs:
            if pickl:
                value = pickle.dumps(value)
            try:
                self.db_write.lpush(key, value)
            except:
                print('Something went wrong while saving "%s" in Redis' % (key))

    def push(self, _input: dict, pickl: bool = True):
        """Push a value to the right of a Redis list"""
        kvs = self.dict_to_keys(_input)
        for key, value, _ in kvs:
            if pickl:
                value = pickle.dumps(value)
            try:
                self.db_write.rpush(key, value)
            except:
                print('Something went wrong while saving "%s" in Redis' % (key))

    def rpop(self, _input: dict):
        """Pop a value from the right of a Redis list"""
        keys = self.search(_input)
        pop_value = None
        for key in keys:
            pop_value = self.db_write.rpop(key)
            break
        if pop_value:
            pop_value = self.decode_value(pop_value)

        return pop_value

    def pop(self, _input: dict):
        """Pop a value from the left of a Redis list"""
        keys = self.search(_input)
        pop_value = None
        for key in keys:
            pop_value = self.db_write.lpop(key)
            break
        if pop_value:
            pop_value = self.decode_value(pop_value)

        return pop_value

    def hset(self, _input: dict):
        """
        Implementation of hset, from redys-py: Set key to value within hash

        Returns:
            1 if HSET created a new field, otherwise 0
            e.g {'Robot':{'lala':{'Parameters': {'Foo':2, 'Bar':3}}}}
        """
        kvs = self.dict_to_keys(_input)
        for key, value, _ in kvs:
            try:
                for hash_field in value:
                    self.db_write.hset(key, hash_field, pickle.dumps(value[hash_field]))
            except:
                print('Something went wrong while saving "%s" in Redis' % (key))

    def hget(self, _input: dict, hash_field: str, search=True):
        """Return the value of a key within the hash name"""
        if search:  # value might be on the key so we need a search
            keys = self.search(_input)
        else:
            # just convert the dict to a key
            keys = [self.dict_to_keys(_input)[0][0]]
        for key in keys:
            value = self.db_read.hget(key, hash_field)
            if value:
                value = self.decode_value(value)
            return value

    def hdel(self, _input: dict, hash_field: str, search=True):
        """Deletes a key within the hash name"""
        if search:
            keys = self.search(_input)
        else:
            # just convert the dict to a key
            keys = [self.dict_to_keys(_input)[0][0]]
        for key in keys:
            return self.db_write.hdel(key, hash_field)

    def get_list(self, _input: dict, search=True) -> Any:
        """Gets a full list from Redis"""
        if search:
            keys = self.search(_input)
        else:
            # just convert the dict to a key
            keys = [self.dict_to_keys(_input)[0][0]]
        for key in keys:
            get_list = self.db_read.lrange(key, 0, -1)
            return self.decode_list(get_list)

    def get_hash(self, _input: dict, search=True) -> Any:
        """Gets a full hash from Redis"""
        if search:
            keys = self.search(_input)
        else:
            # just convert the dict to a key
            keys = [self.dict_to_keys(_input)[0][0]]
        for key in keys:
            get_hash = self.db_read.hgetall(key)
            return self.decode_hash(get_hash)

    def decode_hash(self, _hash):
        """Decodes a full hash from redis"""
        decoded_hash = {}
        for key, val in _hash.items():  # decode 1 by 1
            try:
                decoded_hash[key.decode("utf-8")] = val.decode("utf-8")
            except UnicodeDecodeError:
                decoded_hash[key.decode("utf-8")] = pickle.loads(val)
        return decoded_hash

    def decode_list(self, _list):
        """Decodes a full list from redis"""
        try:
            decoded_list = [elem.decode("utf-8") for elem in _list]
        except UnicodeDecodeError:
            decoded_list = [pickle.loads(elem) for elem in _list]
        return decoded_list

    # ===================  Distributed Events  ============================
    # https://redislabs.com/redis-best-practices/communication-patterns/distributed-events/
    def hset_pub(self, _input: dict):
        """Same as hset with addition publish in a respective channel"""
        kvs = self.dict_to_keys(_input)
        for key, value, _ in kvs:
            value = {hkey: pickle.dumps(hval) for hkey, hval in value.items()}
            changed_hkeys = " ".join([hkey for hkey in value])
            try:
                self.db_write.hmset(key, value)
            except:
                print('Something went wrong while saving "%s" in Redis' % (key))
            self.db_write.publish(key, str(changed_hkeys))

    # ===================  Pipe Commands  =================================
    def create_pipe(self, write=True) -> Pipeline:
        """Create a pipeline"""
        if write:
            return self.db_write.pipeline()
        return self.db_read.pipeline()

    @staticmethod
    def execute_pipe(pipe: Pipeline):
        return pipe.execute()

    # ===================  Convert and Validate  ==========================
    @classmethod
    def validate(
        cls, d: Dict[str, Any], api: Dict[str, Any], base_key: str, keys: List[Tuple[str, Any, Any]]
    ):
        """Validation before safe in database"""
        for k, v in d.items():
            key = base_key
            is_ok = False
            for k_api, _ in api.items():
                if k_api[0] == "$":
                    key += k + ","
                    temp_api = api[k_api]
                    is_ok = True
                    break
                elif k == k_api:
                    key += k + ":"
                    temp_api = api[k]
                    is_ok = True
                    break

            if not is_ok:
                error_msg = f"Structure provided does not exist: {d}"
                LOGGER.error(error_msg)
                raise Exception(error_msg)
            if isinstance(v, dict) and isinstance(temp_api, dict):
                cls.validate(v, temp_api, key, keys)
            else:
                value = v
                if temp_api[0] == "&" and v is not None:
                    key += v
                    value = ""
                key_val = (key, value, temp_api)
                keys.append(key_val)

    def dict_to_keys(self, _input: dict, validate=None):
        # Keys is a list of tuples with (key, value, source)
        keys: List[Tuple[str, Any, Any]] = list()  # careful with class variables...
        self.validate(_input, self.api_struct, "", keys)
        return keys

    @staticmethod
    def keys_to_dict(kv: List[Tuple[str, Any]]):
        kk: Dict[str, Any] = dict()
        for k, v in kv:
            o = kk
            pieces: List[str] = split("[:,]", k)
            if len(pieces) >= 3:
                for idx, h in enumerate(pieces):
                    if idx == len(pieces) - 2:
                        if pieces[-1] == "":
                            o[h] = v
                        else:
                            o[h] = pieces[-1]
                        o = o[h]
                        break

                    o.setdefault(h, dict())
                    try:
                        o[h]
                    except Exception:
                        o[h] = dict()
                    o = o[h]
            else:
                raise Exception("[keys_to_dict] less than 3 elements provided!!!")
        return kk

    @classmethod
    def sort_dict(cls, item: dict) -> dict:
        """
        Sort nested dict.
        Adapted from:
        https://gist.github.com/gyli/f60f0374defc383aa098d44cfbd318eb

        Example:
        Input: {'a': 1, 'c': 3, 'b': {'b2': 2, 'b1': 1}}
        Output: {'a': 1, 'b': {'b1': 1, 'b2': 2}, 'c': 3}
        """
        return {k: cls.sort_dict(v) if isinstance(v, dict) else v for k, v in sorted(item.items())}

    # ===================  By Args stuff  =================================
    def exists_by_args(self, scope: str, **kwargs) -> bool:
        """Check if some key exists in redis giving arguments"""
        search_dict = self.get_search_dict(scope, **kwargs)
        patterns = list()
        exact_keys = list()
        for k, v, s in self.dict_to_keys(search_dict):
            patterns.append(k + "*")
            if is_exact_key(k):
                exact_keys.append(k)

        # any of these keys matches the patterns, and can be found without scanning
        if exact_keys and self.db_read.exists(*exact_keys):
            return True

        prefix = longest_common_prefix(patterns) + "*"
        found = self.find_keys(prefix)
        for pattern in patterns:
            if any(fnmatch.fnmatch(elem, pattern) for elem in found):
                return True
        return False

    def search_by_args(self, scope, **kwargs) -> Tuple[dict, int]:
        """Search keys in redis giving arguments"""
        search_dict = self.get_search_dict(scope, **kwargs)
        keys = self.search(search_dict)
        kv = list()
        for elem in keys:
            kv.append((elem, ""))
        # return the dict without the values
        return self.keys_to_dict(kv), len(keys)

    def get_by_args(self, scope, **kwargs) -> dict:
        """Get keys from redis giving arguments"""
        search_dict = self.get_search_dict(scope, **kwargs)
        return self.get(search_dict)

    def delete_by_args(self, scope, **kwargs):
        """Delete keys in redis giving arguments"""
        search_dict = self.get_search_dict(scope, **kwargs)
        return self.unsafe_delete(search_dict)

    def subscribe_by_args(self, scope, function, **kwargs):
        """Subscribe to a redis pattern giving arguments"""
        search_dict = self.get_search_dict(scope, **kwargs)
        task = self.loop.create_task(self.subscribe(search_dict, function))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def subscribe_by_args_decoded(self, scope, function: Subscriber, **kwargs):
        """Same as subscribe_by_args but decodes the notification
        sent back by Redis"""

        def decode_callback(msg: Tuple[bytes, str]):
            key, event = msg
            key = key.decode("utf-8")[len("__keyspace@0__:") :]  # remove prefix
            val = self.keys_to_dict([(key, "")])
            deleted = event == "del"
            function(val, deleted=deleted)

        self.subscribe_by_args(scope, decode_callback, **kwargs)

    @staticmethod
    def dict_to_args(_input: dict) -> dict:
        """
        Flatten a nested dictionary into a flat args structure.

        Example:
        Input:
        {
            'Node': {
                'transition_flow': {
                    'LastUpdate': {
                        'date': '09/12/2021 at 14:37:19',
                        'user': 'movai'
                    }
                }
            }
        }

        Output:
        {
            'Scope': 'Node',
            'name': 'transition_flow',
            'LastUpdate': ['date', 'user'],
            'date': '09/12/2021 at 14:37:19',
            'user': 'movai'
        }
        """

        final_dict = {}

        scope, scope_value = next(iter(_input.items()))
        final_dict["Scope"] = scope

        name, name_value = next(iter(scope_value.items()))
        final_dict["Name"] = name

        def recursive(d: dict):
            for key, value in d.items():
                if key == "*":
                    continue

                if isinstance(value, dict):
                    final_dict[key] = list(value.keys())
                    recursive(value)
                else:
                    final_dict[key] = value

        recursive(name_value)
        return final_dict

    def get_search_dict(self, scope: str, **kwargs) -> dict:
        """Get the search dictionary from the args"""
        try:
            kwargs[scope] = kwargs["Name"]
        except Exception:
            pass
        star = {scope: self.api_star[scope]}
        return self.args_to_dict(star, kwargs)

    @staticmethod
    def template_to_star(_input: Dict[str, Any]):
        def change_keys(d: Dict[str, Any]):
            n: Dict[str, StrOrDictRecursive] = {}
            for k, v in d.items():
                key = k
                if "$" in k:
                    key = "*"

                if isinstance(v, dict):
                    n[key] = change_keys(v)
                else:
                    n[key] = "*"
            return n

        new = change_keys(_input)
        return new

    @staticmethod
    def args_to_dict(_input: dict, _replaces: dict) -> dict:
        new = dict()
        repl = _replaces

        def change_keys(d: Dict, n: Dict, c):
            got_some = 0
            for k, v in d.items():
                if isinstance(v, dict):
                    if k == "*":
                        got_some = 1
                        change = None
                        n[c] = dict()
                        nn = n[c]
                        break
                    if k in repl:
                        got_some = 1
                        change = repl[k]
                        n[k] = dict()
                        nn = n[k]
                        break
                else:
                    if k in repl:
                        got_some = 2
                        change = repl[k]
                        n[k] = change
                        nn = n[k]
                        break
            if got_some == 1:
                change_keys(v, nn, change)
            elif got_some != 2:
                star_finish(d, n)

        def star_finish(d, n):
            for k, v in d.items():
                if isinstance(v, dict):
                    n[k] = dict()
                    star_finish(v, n[k])
                else:
                    n[k] = v

        change_keys(_input, new, None)
        return new

    @staticmethod
    def update_dict(d: dict, u: Any):
        def update(d):
            for k, v in d.items():
                if isinstance(v, dict):
                    update(v)
                else:
                    d[k] = u

        if d == {}:
            return u
        elif u == {}:
            return d
        else:
            update(d)
        return d

    @staticmethod
    def get_from_path(base_dict: dict, path: str) -> Any:
        """Returns value from the specified path"""
        curr = base_dict
        # Gets rid of first '%%' as it's unnecessary
        pieces = path.split("%%")[1:]
        while len(pieces) and isinstance(curr, dict):
            key = pieces.pop(0)
            curr = curr.get(key)
            # Check if path exists
        if len(pieces):
            LOGGER.debug("Couldn't process %s on dict %s", path, base_dict)
            return None
        return curr

    @staticmethod
    def set_dict(base: dict, path: str, value: Any) -> None:
        """Appends value to dict with specified path"""
        keys = path.split("%%")[1:]  # Gets rid of first '%%' as it's unnecessary
        latest = keys.pop()
        for k in keys:
            base = base.setdefault(k, {})
        base.setdefault(latest, value)

    @staticmethod
    def dict_to_paths(value, path: str = "") -> Generator[str, None, None]:
        """Returns list with all dict as string paths"""
        if isinstance(value, dict):
            if not value.items():
                yield from MovaiDB.dict_to_paths(False, path)
            for key, val in value.items():
                path2 = "{}%%{}".format(path, key)
                yield from MovaiDB.dict_to_paths(val, path2)
        else:
            yield path

    @staticmethod
    def break_paths(path: Union[List[str], str]) -> List[str]:
        """Return list with paths broken down"""
        if not isinstance(path, list):
            path = path.split("%%")[1:]
        if len(path) <= 1:
            return ["%%" + "".join(path)]
        beginning = path
        remaining = [*path]
        remaining.pop()
        return ["%%" + "%%".join(beginning)] + MovaiDB.break_paths(remaining)

    @staticmethod
    def validate_path(path: str, structure: dict) -> Optional[str]:
        # Translate dict to list of paths
        struct_paths = [p for p in MovaiDB.dict_to_paths(structure)]
        p1 = path
        exists = None
        for p2 in struct_paths:
            if p1 == p2:
                exists = p2
                break
            p1_split = p1.split("%%")[1:]
            p2_split = p2.split("%%")[1:]
            if len(p2_split) == len(p1_split):
                for k, v in enumerate(p2_split):
                    if "$" in v:
                        p2_split[k] = p1_split[k]
                if p1_split == p2_split:
                    exists = "%%" + "%%".join(p2_split)
                    break
            elif len(p1_split) > len(p2_split):
                for k, v in enumerate(p2_split):
                    if "$" in v:
                        p2_split[k] = p1_split[k]
                p1_join = "%%" + "%%".join(p1_split)
                p2_join = "%%" + "%%".join(p2_split)
                for bp in MovaiDB.break_paths(p1_join):
                    if bp == p2_join:
                        exists = bp
                        break
        return exists

    @staticmethod
    def calc_scope_update(old_dict: dict, new_dict: dict, structure: dict) -> List[Dict[str, Any]]:
        """Calculate scope updates dicts"""
        from deepdiff import DeepDiff

        # Translate dict to list of paths
        old_dict_paths = [p for p in MovaiDB.dict_to_paths(old_dict)]
        # Translate dict to list of paths
        new_dict_paths = [p for p in MovaiDB.dict_to_paths(new_dict)]
        # Validate paths against structure

        old_dict_paths_valid = []
        for path in old_dict_paths:
            valid_path = MovaiDB.validate_path(path, structure)
            if valid_path:
                old_dict_paths_valid.append(valid_path)

        new_dict_paths_valid = []
        for path in new_dict_paths:
            valid_path = MovaiDB.validate_path(path, structure)
            if valid_path:
                new_dict_paths_valid.append(valid_path)

        # Merge both paths to create unique list of paths to check for differences
        paths_list = list(set(old_dict_paths_valid) | set(new_dict_paths_valid))
        scope_updates = []
        for path in paths_list:
            first_dict = {}
            MovaiDB.set_dict(first_dict, path, MovaiDB.get_from_path(old_dict, path))
            second_dict = {}
            MovaiDB.set_dict(second_dict, path, MovaiDB.get_from_path(new_dict, path))
            to_delete: Optional[Dict] = {}

            diff = DeepDiff(first_dict, second_dict)
            if diff:
                # Check differences and build to_set and to_delete dict_keys
                type_changes = diff.get("type_changes", False)
                type_changes_value = type_changes.popitem()[1] if type_changes else None

                # Build to_delete key
                if type_changes_value is None or not type_changes_value.get("old_value") is None:
                    MovaiDB.set_dict(to_delete, path, "*")
                else:
                    to_delete = None

                # Build to_set key
                if type_changes_value is None or not type_changes_value.get("new_value") is None:
                    to_set = second_dict
                else:
                    to_set = None

                # Append results to list of scope updates
                scope_updates.append(
                    {
                        "path": path,
                        # If to set exists ignore to_delete
                        "to_delete": to_delete if not to_set else None,
                        "to_set": to_set,
                    }
                )

        return scope_updates

    def get_keys_sync(self, pattern: str) -> list:
        """Get all redis keys matching pattern.

        Args:
            pattern (str): Redis key pattern

        Returns:
            list: List of keys matching the pattern
        """
        _conn = self.movaidb.db_slave
        cursor = 0
        keys: List[str] = []

        while True:
            cursor, batch = _conn.scan(
                cursor=cursor,
                match=pattern,
                count=1000,
            )
            for key in batch:
                if isinstance(key, bytes):
                    key = key.decode("utf-8")
                keys.append(key)

            if cursor == 0:
                break

        keys.sort(key=str.lower)
        return keys

    async def get_keys(self, pattern: str) -> list:
        """Get all redis keys matching pattern.

        Args:
            pattern (str): Redis key pattern

        Returns:
            list: List of keys matching the pattern
        """
        _conn: aioredis.Redis = self.movaidb.db_slave
        keys = await _conn.keys(pattern)
        keys.sort(key=lambda x: x.lower())
        return keys

    async def mget(self, keys: List[bytes]) -> Dict[str, Any]:
        """Get values using redis mget.

        Args:
            keys (List[bytes]): List of keys, e.g. [b'Configuration:app-adminboard,Label:']

        Returns:
            Dict[str, Any]: Dictionary of key-value pairs
        """
        if not keys:
            return {}

        _conn: aioredis.Redis = self.movaidb.db_slave
        output = []

        try:
            values = await _conn.mget(*keys)
        except Exception as e:
            LOGGER.error(str(e))
            return {}

        for key, value in zip(keys, values):
            try:
                if isinstance(key, bytes):
                    key = key.decode("utf-8")
                if not value:
                    # not a string
                    value = await self.get_key_val(_conn, key)
                else:
                    value = self.decode_value_by_type("string", value)

            except ValueError:
                value = None

            output.append((key, value))

        return self.keys_to_dict(output)

    async def get_key_values(self, keys):
        """Get key value

        Args:
            keys (Union[str, List[str]]): The key or list of keys to fetch values for.

        Returns:
            dict: A dictionary mapping keys to their corresponding values.

        """
        output = {}
        key_values = []
        _conn: aioredis.Redis = self.movaidb.db_slave
        if not isinstance(keys, list):
            keys = [keys]
        tasks = []
        for key in keys:
            tasks.append(self.get_key_val(_conn, key))
        values = await asyncio.gather(*tasks)
        for key, value in zip(keys, values):
            if isinstance(key, bytes):
                key_values.append((key.decode("utf-8"), value))
            else:
                key_values.append((key, value))
        output = self.keys_to_dict(key_values)
        return output

    async def get_key_val(self, _conn, key: str):
        """Get value by type of key.

        Args:
            _conn: Redis connection (aioredis.Redis)
            key (str): Redis key

        Returns:
            value: Value of the key

        Raises:
            ValueError: If the Redis type is unexpected
        """
        type_ = await _conn.type(key)

        # get redis type
        type_ = type_.decode("utf-8")

        # get value by redis type
        if type_ == "string":
            value = await _conn.get(key)
        elif type_ == "list":
            value = await _conn.lrange(key, 0, -1)
        elif type_ == "hash":
            value = await _conn.hgetall(key)
        else:
            raise ValueError(f"Unexpected type: {type_} for key: {key}")

        # return decode value
        return self.decode_value_by_type(type_, value)

    def decode_value_by_type(self, type_: Literal["string", "list", "hash"], value: Any):
        """Decode value by Redis type.

        Args:
            type_ (str): Redis type ("string", "list", or "hash")
            value (Any): Value to decode

        Returns:
            Decoded value
        """
        import json
        import yaml

        if type_ == "string":
            value = self.decode_value(value)
        elif type_ == "list":
            value = self.decode_list(value)
        elif type_ == "hash":
            value = self.sort_dict(self.decode_hash(value))
        else:
            raise ValueError(f"Unexpected type: {type_} for value: {value}")

        try:  # Json cannot dump ROS Messages
            json.dumps(value)
        except Exception:
            try:
                value = yaml.load(str(value), Loader=yaml.SafeLoader)
            except Exception:
                value = None

        return value

    def get_keys_from_pattern(self, _pattern) -> List[str]:
        """
        Converts a pattern dictionary into a list of keys based on the specified scope.

        This method takes a pattern dictionary, extracts the "Scope" key, and uses it to
        retrieve a search dictionary from the database. It then converts the search dictionary
        into a list of keys.

        Args:
            _pattern (PatternDict): A dictionary containing the pattern to be converted.
                                    Must include a "Scope" key.

        Returns:
            List[str]: A list of keys derived from the pattern. Returns an empty list if an
                        error occurs during the process.
        """
        try:
            pattern = _pattern.copy()
            scope = pattern.pop("Scope")
            search_dict = self.get_search_dict(scope, **pattern)

            keys = []
            for elem in self.dict_to_keys(search_dict, validate=False):
                key, _, _ = elem
                keys.append(key)
            return keys
        except Exception as e:
            LOGGER.error(e)
            return []
