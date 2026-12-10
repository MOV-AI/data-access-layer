"""Tests for the Redis subscription that is made again whenever it is lost."""
import asyncio
from unittest import mock

import pytest

from dal.movaidb import subscription
from dal.movaidb.subscription import keep_subscribed

PATTERN = "__keyspace@*__:*Robot:r1,Actions:*"


class Channel:
    """A subscription channel that passes on some messages and then is closed."""

    def __init__(self, messages, on_close=None):
        self._messages = list(messages)
        self._on_close = on_close

    async def wait_message(self):
        if self._messages:
            return True
        if self._on_close is not None:
            self._on_close()
        return False

    async def get(self, encoding=None):
        return self._messages.pop(0)


class Pool:
    """A pool whose connections subscribe to the given channels, one per subscription.

    It is closed once the last channel is closed, which ends keep_subscribed.
    """

    def __init__(self, *channel_messages):
        self.closed = False
        self.channels = [Channel(messages) for messages in channel_messages]
        if self.channels:
            self.channels[-1]._on_close = self._close
        self.connections = []
        self.acquire = mock.AsyncMock(side_effect=self._acquire)
        self.release = mock.Mock()

    def _close(self):
        self.closed = True

    async def _acquire(self):
        conn = mock.Mock(name="connection %s" % len(self.connections))
        self.connections.append(conn)
        return conn

    def redis(self, conn):
        """The aioredis.Redis of a connection: it subscribes to the next channel."""
        client = mock.Mock()
        client.psubscribe = mock.AsyncMock(return_value=[self.channels.pop(0)])
        return client


def run_async(coroutine):
    """Runs a coroutine in a loop of its own, leaving the current event loop as it is."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


def run(pool, on_message, **kwargs):
    with mock.patch.object(subscription.aioredis, "Redis", side_effect=pool.redis):
        run_async(keep_subscribed(pool, PATTERN, on_message, **kwargs))


@pytest.fixture(autouse=True)
def no_retry_wait():
    with mock.patch.object(subscription, "RETRY_INTERVAL", 0):
        yield


@pytest.fixture
def logger():
    with mock.patch.object(subscription, "LOGGER") as logger:
        yield logger


class TestKeepSubscribed:
    def test_messages_are_passed_on_between_the_hooks(self):
        pool = Pool([(b"channel", b"rpush"), (b"channel", b"del")])
        steps = []

        run(
            pool,
            steps.append,
            before_subscribe=lambda: steps.append("before"),
            after_subscribe=lambda: steps.append("after"),
        )

        assert steps == ["before", "after", (b"channel", b"rpush"), (b"channel", b"del")]

    def test_a_lost_subscription_is_made_again(self, logger):
        pool = Pool([(b"channel", b"one")], [(b"channel", b"two")])
        received = []
        subscribed = mock.Mock()

        run(
            pool,
            received.append,
            before_subscribe=subscribed.before,
            after_subscribe=subscribed.after,
        )

        assert received == [(b"channel", b"one"), (b"channel", b"two")]
        assert subscribed.before.call_count == subscribed.after.call_count == 2
        logger.warning.assert_called_once()
        logger.info.assert_called_once()
        # the connection of a lost subscription is dropped, not used again
        first = pool.connections[0]
        first.close.assert_called_once_with()
        pool.release.assert_any_call(first)

    def test_subscribing_is_tried_until_redis_is_back(self, logger):
        pool = Pool([(b"channel", b"one")])
        conn = mock.Mock(name="connection")
        pool.acquire.side_effect = [ConnectionRefusedError(), OSError(), conn]
        received = []

        run(pool, received.append)

        assert received == [(b"channel", b"one")]
        assert pool.acquire.await_count == 3
        # the failure is logged when it starts, and so is the recovery
        logger.warning.assert_called_once()
        logger.info.assert_called_once()

    def test_a_failing_message_does_not_end_the_subscription(self, logger):
        pool = Pool([(b"channel", b"bad"), (b"channel", b"good")])
        received = []

        def on_message(message):
            if message[1] == b"bad":
                raise ValueError("bad message")
            received.append(message)

        run(pool, on_message)

        assert received == [(b"channel", b"good")]
        assert pool.acquire.await_count == 1
        logger.error.assert_called_once()

    def test_a_connection_error_while_handling_a_message_subscribes_again(self):
        pool = Pool([(b"channel", b"pop fails"), (b"channel", b"lost")], [(b"channel", b"two")])
        received = []

        def on_message(message):
            if message[1] == b"pop fails":
                raise asyncio.TimeoutError()
            received.append(message)

        run(pool, on_message)

        # the rest of the old subscription is not read
        assert received == [(b"channel", b"two")]
        assert pool.acquire.await_count == 2

    def test_cancelling_drops_the_connection(self):
        pool = Pool([])

        async def main():
            pool.channels[0].wait_message = mock.AsyncMock(side_effect=asyncio.CancelledError())
            with mock.patch.object(subscription.aioredis, "Redis", side_effect=pool.redis):
                await keep_subscribed(pool, PATTERN, mock.Mock())

        with pytest.raises(asyncio.CancelledError):
            run_async(main())

        pool.connections[0].close.assert_called_once_with()
        pool.release.assert_called_once_with(pool.connections[0])
