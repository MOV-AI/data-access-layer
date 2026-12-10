import time
from unittest import mock

import pytest


class TestRobotStatus:
    def test_the_pulse_is_written_and_expires(self, global_db):
        """Tests that the pulse fields are written in a hash that removes itself."""

        from dal.scopes.robot import Robot

        Robot.cls_update_pulse("pulse_robot", {"boot": "abc", "seq": 3, "loop_age": 1.5})

        key = "movai:robot_pulse:pulse_robot"
        assert global_db.db_write.hgetall(key) == {
            b"boot": b"abc",
            b"seq": b"3",
            b"loop_age": b"1.5",
        }
        assert 0 < global_db.db_write.ttl(key) <= 3600
        global_db.db_write.delete(key)

    def test_a_call_fails_instead_of_hanging(self, global_db):
        """Tests that a call on a Redis that does not answer gives up after the time limit."""

        import redis

        from dal.movaidb.database import MovaiDB, Redis

        # pools like the ones of Redis, with a short time limit
        pools = object.__new__(Redis)
        with mock.patch.object(MovaiDB, "REDIS_SOCKET_TIMEOUT", 0.5):
            pools.__init__()
        client = pools.db_global
        client.ping()

        # Redis stops answering every client for a while, like a link that went silent
        pause = 2.0
        global_db.db_write.execute_command("CLIENT", "PAUSE", int(pause * 1000))
        paused = time.monotonic()
        try:
            with pytest.raises(redis.exceptions.TimeoutError):
                client.set("movai:test_time_limit", 1)
            assert time.monotonic() - paused < pause
        finally:
            # the other tests wait for Redis to answer again
            time.sleep(max(0.0, pause - (time.monotonic() - paused)))
            pools.master_pool.disconnect()
