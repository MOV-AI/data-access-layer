"""
   Copyright (C) Mov.ai  - All Rights Reserved
   Unauthorized copying of this file, via any medium is strictly prohibited
   Proprietary and confidential

   A Redis subscription that is made again whenever it is lost.
"""
import asyncio
import inspect
from typing import Any, Callable, Optional

import aioredis

from movai_core_shared.logger import Log

LOGGER = Log.get_logger(__name__)

# Seconds between two attempts to subscribe, doubling from RETRY_MIN_INTERVAL up to RETRY_INTERVAL.
RETRY_MIN_INTERVAL = 1.0
RETRY_INTERVAL = 5.0
# seconds to wait for Redis while subscribing
SUBSCRIBE_TIMEOUT = 5.0
# seconds between two pings on a subscription, and seconds to wait for the reply
PING_INTERVAL = 30.0
PING_TIMEOUT = 10.0
# Failures of a message handler that mean Redis cannot be reached, so the subscription is
# made again. Any other failure is a problem of that message only.
CONNECTION_ERRORS = (aioredis.RedisError, ConnectionError, OSError, asyncio.TimeoutError)


async def _call(function: Callable[..., Any], *args) -> None:
    """Calls a function that may be a coroutine function."""
    result = function(*args)
    if inspect.isawaitable(result):
        await result


async def close_if_silent(conn: aioredis.RedisConnection) -> None:
    """
    Pings a subscription connection, and closes it when Redis does not answer.

    A subscription only listens: when its link silently stops working nothing tells, and it
    would wait for messages forever. Closing the connection closes its channels, which is
    how a lost subscription is noticed. Ends when the connection is closed.

    Args:
        conn: The connection of the subscription.

    """
    try:
        while not conn.closed:
            await asyncio.sleep(PING_INTERVAL)
            await asyncio.wait_for(conn.execute("PING"), PING_TIMEOUT)
    except asyncio.TimeoutError:
        LOGGER.warning("No reply to a ping in %s s, closing the subscription", PING_TIMEOUT)
        conn.close()
    except aioredis.RedisError:
        # the connection was closed meanwhile
        pass


async def keep_subscribed(
    pool: aioredis.ConnectionsPool,
    pattern: str,
    on_message: Callable[[Any], Any],
    *,
    before_subscribe: Optional[Callable[[], Any]] = None,
    after_subscribe: Optional[Callable[[], Any]] = None,
    encoding: Optional[str] = None,
) -> None:
    """
    Subscribes to a pattern and passes on its messages, subscribing again whenever the
    subscription is lost, until cancelled or the pool is closed.

    Messages sent while not subscribed are lost.

    Args:
        pool: The pool to take the subscription connection from, such as the
            slave_pubsub or local_pubsub of AioRedisClient.
        pattern: The pattern to subscribe to.
        on_message: Called with each message, a (channel, message) tuple. A failure is
            logged and the next message is passed on, unless it is one of
            CONNECTION_ERRORS, which makes the subscription be made again.
        before_subscribe: Called before subscribing.
        after_subscribe: Called once subscribed, before the first message is passed on:
            the messages sent from then on are passed on.
        encoding: Decodes the messages, which are bytes by default.

    """
    failing = False
    delay = RETRY_MIN_INTERVAL
    while True:
        conn = None
        ping_task = None
        try:
            # Call the before_subscribe hook if provided
            if before_subscribe is not None:
                await _call(before_subscribe)

            # Acquire a connection from the pool with a timeout
            conn = await asyncio.wait_for(pool.acquire(), SUBSCRIBE_TIMEOUT)
            (channel,) = await asyncio.wait_for(
                aioredis.Redis(conn).psubscribe(pattern), SUBSCRIBE_TIMEOUT
            )
            ping_task = asyncio.ensure_future(close_if_silent(conn))
            # Call the after_subscribe hook if provided
            if after_subscribe is not None:
                await _call(after_subscribe)

            # Re-subscription was successful after a failure
            delay = RETRY_MIN_INTERVAL
            if failing:
                LOGGER.info("Subscribed again to %s", pattern)
                failing = False

            # Process messages from the channel as long as it is open
            while await channel.wait_message():
                message = await channel.get(encoding=encoding)
                try:
                    await _call(on_message, message)
                except CONNECTION_ERRORS:
                    # Connection lost or subscription failed, will retry
                    raise
                except Exception:  # pylint: disable=broad-except
                    # one failed message must not end the subscription
                    LOGGER.error("Failed to handle a message of %s", pattern, exc_info=True)
            # No more messages on open channel - Redis restarted or the connection dropped
            raise aioredis.ChannelClosedError("the subscription was closed")
        except Exception as exc:  # pylint: disable=broad-except
            if isinstance(exc, aioredis.PoolClosedError) or pool.closed:
                # closed on purpose, when shutting down
                return
            if not failing:
                # Connection lost or subscription failed, will retry
                LOGGER.warning("Not subscribed to %s, trying again: %r", pattern, exc)
                failing = True
        finally:
            if ping_task is not None:
                ping_task.cancel()
            if conn is not None:
                # a connection that subscribed cannot run other commands, it is dropped
                conn.close()
                if not pool.closed:
                    pool.release(conn)
        await asyncio.sleep(delay)
        delay = min(delay * 2, RETRY_INTERVAL)
