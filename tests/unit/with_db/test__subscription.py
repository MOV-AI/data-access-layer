import asyncio
import time
from unittest import mock

PATTERN = "movai:test_subscription:*"


async def _wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


class TestKeepSubscribed:
    def test_a_killed_subscription_is_made_again(self, global_db, docker_ip):
        """Tests that messages arrive again after Redis drops the subscription connection."""

        import aioredis

        from dal.movaidb import subscription

        received = []
        subscriptions = []

        async def main():
            pool = await aioredis.create_pool((docker_ip, 6380), minsize=1, maxsize=5)
            task = asyncio.ensure_future(
                subscription.keep_subscribed(
                    pool,
                    PATTERN,
                    received.append,
                    after_subscribe=lambda: subscriptions.append(True),
                    encoding="utf-8",
                )
            )
            try:
                # Send the first message and wait until it is received
                await _wait_until(lambda: len(subscriptions) == 1)
                global_db.db_write.publish("movai:test_subscription:a", "one")
                await _wait_until(lambda: len(received) == 1)

                # Simulate a connection drop, like Redis restarting or the connection dropping
                global_db.db_write.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
                # Wait until the subscription is re-established after the connection is killed
                await _wait_until(lambda: len(subscriptions) == 2)

                # Send the second message and wait until it is received
                global_db.db_write.publish("movai:test_subscription:b", "two")
                await _wait_until(lambda: len(received) == 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                pool.close()
                await pool.wait_closed()

        loop = asyncio.new_event_loop()
        try:
            with mock.patch.object(subscription, "RETRY_INTERVAL", 0.1):
                loop.run_until_complete(main())
        finally:
            loop.close()

        assert received == [
            (b"movai:test_subscription:a", "one"),
            (b"movai:test_subscription:b", "two"),
        ]
