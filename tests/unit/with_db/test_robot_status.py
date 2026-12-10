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

    def test_the_names_of_the_robots_are_listed(self, global_db):
        """Tests that every robot of the fleet is listed with its name, by robot id."""

        from dal.scopes.robot import Robot

        global_db.set({"Robot": {"names_robot_1": {"RobotName": "tugbot"}}})
        global_db.set({"Robot": {"names_robot_2": {"RobotName": "forklift"}}})
        try:
            names = Robot.cls_get_names()
            assert names["names_robot_1"] == "tugbot"
            assert names["names_robot_2"] == "forklift"
        finally:
            global_db.unsafe_delete({"Robot": {"names_robot_1": "**"}})
            global_db.unsafe_delete({"Robot": {"names_robot_2": "**"}})

    def test_the_signs_of_life_of_the_robots_are_read(self, global_db):
        """Tests that the status timestamp and the pulse written by a robot are read back."""

        from dal.scopes.robot import Robot

        Robot.cls_update_status("signs_robot", {"timestamp": 12.5, "active_flow": ""}, db="global")
        Robot.cls_update_pulse("signs_robot", {"boot": "abc", "seq": 7, "loop_age": 0.2})
        # a robot whose software sends no pulse
        Robot.cls_update_status("old_robot", {"timestamp": 3.0}, db="global")
        try:
            signs = Robot.cls_get_signs_of_life(["signs_robot", "old_robot", "unknown_robot"])
            assert signs == {
                "signs_robot": (12.5, {"boot": "abc", "seq": "7", "loop_age": "0.2"}),
                "old_robot": (3.0, None),
                "unknown_robot": (None, None),
            }
        finally:
            global_db.db_write.delete(
                "Robot:signs_robot,Status:",
                "Robot:old_robot,Status:",
                "movai:robot_pulse:signs_robot",
            )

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
