"""
   Copyright (C) Mov.ai  - All Rights Reserved
   Unauthorized copying of this file, via any medium is strictly prohibited
   Proprietary and confidential

   Developers:
   - Manuel Silva (manuel.silva@mov.ai) - 2020
   - Tiago Paulino (tiago@mov.ai) - 2020

   Module that implements Robot namespace
"""
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple
import asyncio
import uuid
import pickle

from movai_core_shared.core.message_client import MessageClient, AsyncMessageClient
from movai_core_shared.exceptions import DoesNotExist
from movai_core_shared.consts import (
    COMMAND_HANDLER_MSG_TYPE,
    TIMEOUT_SEND_CMD_RESPONSE,
    DeactivationType,
)
from movai_core_shared.common.time import get_current_time_with_timezone
from movai_core_shared.envvars import SPAWNER_BIND_ADDR, DEVICE_NAME
from movai_core_shared.logger import Log

from dal.scopes.scope import Scope
from dal.movaidb import MovaiDB
from dal.scopes.fleetrobot import FleetRobot, Role
from .configuration import Configuration

if TYPE_CHECKING:
    from movai_core_shared.messages.alert_data import (
        AlertActivationData,
        AlertData,
    )


LOGGER = Log.get_logger("dal.mov.ai")

PULSE_KEY = "movai:robot_pulse:%s"
# seconds a pulse is kept after the last one, so the pulse of a robot that left is removed
PULSE_EXPIRE = 3600
# The status of a robot, a hash rewritten by the robot every few seconds with a new timestamp
STATUS_KEY = "Robot:%s,Status:"


class Robot(Scope):
    """Robot class that deals with robot related stuff

    You should also read the page :doc:`/robot_parameters`
    for a deep dive on the Parameters feature.
    """

    spawner_client: MessageClient
    async_spawner_client: AsyncMessageClient

    scope = "Robot"

    def __init__(self):
        robot_struct = MovaiDB("local").search_by_args("Robot", Name="*")[0]

        if robot_struct:
            for name in robot_struct["Robot"]:
                super().__init__(scope="Robot", name=name, version="latest", new=False, db="local")
                try:
                    self.__dict__["fleet"] = FleetRobot(name)
                    self.RobotName = self.fleet.RobotName
                except DoesNotExist:
                    self.__dict__["fleet"] = FleetRobot(name, new=True)
                    self.fleet.RobotName = self.RobotName
                break  # only first is used if more exist (by some dark magic)

        else:  # no robot exists so lets init one
            unique_id = uuid.uuid4()

            # Use DEVICE_NAME if available to avoid race condition with temporary auto-generated names
            if DEVICE_NAME == "UNDEFINED_ROBOT_NAME":
                robot_name = f"robot_{unique_id.hex[0:6]}"
            else:
                robot_name = DEVICE_NAME

            LOGGER.debug(
                f"Initializing Robot Scope: No existing Robot found in local db, initializing new Robot(Scope) {robot_name} with id {unique_id.hex}"
            )

            super().__init__(
                scope="Robot",
                name=unique_id.hex,
                version="latest",
                new=True,
                db="local",
            )
            self.RobotName = robot_name

            self.__dict__["fleet"] = FleetRobot(unique_id.hex, new=True)
            self.fleet.RobotName = robot_name
            self.RobotType = ""
            self.fleet.RobotType = ""
            self.RobotModel = ""
            self.fleet.RobotModel = ""
            self.Role = ""
            self.fleet.Role = ""
        # default : ipc:///opt/mov.ai/comm/SpawnerServer-{DEVICE_NAME}-{FLEET_NAME}.sock"
        server = SPAWNER_BIND_ADDR
        self.__dict__["spawner_client"] = MessageClient(server_addr=server, robot_id=self.name)
        self.__dict__["async_spawner_client"] = AsyncMessageClient(
            server_addr=server, robot_id=self.name
        )

    def set_active_scene(self, scene: str):
        """Set the local active scene of the Robot"""
        self.ActiveScene = scene

    def get_active_scene(self) -> Optional[str]:
        """Get the local active scene of the Robot"""
        return self.ActiveScene if hasattr(self, "ActiveScene") else "NOT_SET"

    def set_active_flow(self, flow: str):
        """Set the local active flow of the Robot"""
        self.ActiveFlow = flow

    def get_active_flow(self) -> Optional[str]:
        """Get the local active flow of the Robot"""
        return self.ActiveFlow if hasattr(self, "ActiveFlow") else "NOT_SET"

    def set_ip(self, ip_address: str):
        """Set the IP Adress of the Robot"""
        self.IP = ip_address
        self.fleet.IP = ip_address

    def set_name(self, name: str):
        """Set the Name of the Robot"""
        self.RobotName = name
        self.fleet.RobotName = name

    def set_type(self, rType: str):
        """Set the Type of the Robot"""
        self.RobotType = rType
        self.fleet.RobotType = rType

    def set_model(self, model: str):
        """Set the Model of the Robot"""
        self.RobotModel = model
        self.fleet.RobotModel = model

    def set_role(self, role: Role):
        """Set the Role of the Robot"""
        self.Role = role.value
        self.fleet.Role = role.value

    def add_active_alert(
        self,
        alert_id: str,
        data: "AlertActivationData",
    ):
        """Add an active alert to the Robot"""
        if "ActiveAlerts" not in self.fleet.__dict__:
            self.fleet.ActiveAlerts = {}

        if alert_id in self.fleet.ActiveAlerts:
            return

        self.fleet.ActiveAlerts[alert_id] = data.model_dump()

    def pop_alert(
        self, alert_id: str, deactivation_type: str = DeactivationType.REQUESTED
    ) -> Optional["AlertData"]:
        """Remove an active alert from the Robot"""
        from movai_core_shared.messages.alert_data import (
            AlertActivationData,
            AlertDeactivationData,
            AlertData,
        )

        if "ActiveAlerts" in self.fleet.__dict__:
            if alert_id in self.fleet.ActiveAlerts:
                alert = self.fleet.ActiveAlerts.pop(alert_id)

                activation = AlertActivationData(**alert)
                deactivation = AlertDeactivationData(
                    deactivation_date=get_current_time_with_timezone(),
                    deactivation_type=deactivation_type,
                )
                return AlertData(
                    alert_id=alert_id,
                    **activation.model_dump(),
                    **deactivation.model_dump(),
                )

    def clear_alerts(
        self, deactivation_type: str = DeactivationType.REQUESTED
    ) -> List["AlertData"]:
        """Clear all active alerts from the Robot"""
        from movai_core_shared.messages.alert_data import (
            AlertActivationData,
            AlertDeactivationData,
            AlertData,
        )

        if "ActiveAlerts" in self.__dict__:
            LOGGER.warning(f"Clearing all alerts from robot {self.RobotName}")
            alert_metrics = []
            for alert_id, alert in self.fleet.ActiveAlerts.items():
                activation = AlertActivationData(**alert)
                deactivation = AlertDeactivationData(
                    deactivation_date=get_current_time_with_timezone(),
                    deactivation_type=deactivation_type,
                )
                alert_metric = AlertData(
                    alert_id=alert_id,
                    **activation.model_dump(),
                    **deactivation.model_dump(),
                )
                alert_metrics.append(alert_metric)
            self.fleet.ActiveAlerts.clear()
            return alert_metrics

    def _get_active_alerts(self) -> List[str]:
        """Get a list of active alert IDs for the Robot

        Returns:
            List[str]: List of active alert IDs.
        """
        if "ActiveAlerts" in self.fleet.__dict__:
            return list(self.fleet.ActiveAlerts.keys())
        return []

    def send_cmd(self, command, *, flow=None, node=None, port=None, data=None) -> None:
        """Send an action command to the Robot

        if wait_for_status is True, we assume the Robot will return a message"""
        command_data = {}
        if command:
            command_data["command"] = command

        if flow:
            command_data["flow"] = flow

        if node:
            command_data["node"] = node

        if port:
            command_data["port"] = port

        if data:
            command_data["data"] = data

        req_data = {"command_data": command_data}

        if (
            self.RobotName == DEVICE_NAME
            and hasattr(self, "spawner_client")
            and self.spawner_client is not None
        ):
            self.spawner_client.send_request(COMMAND_HANDLER_MSG_TYPE, req_data)
        else:
            if command == "TRANS":
                LOGGER.warning(
                    f"Going to send command {command} to Robot {self.RobotName} through redis! Transition failed as spawner is no longer listening to redis! "
                    f"Is zmq set? ({hasattr(self, 'spawner_client')}) | "
                    f"Is zmq client initialized? ({self.spawner_client is not None}) | "
                    f"It the target of command the robot himself? {self.RobotName == DEVICE_NAME}"
                )
            command_data = pickle.dumps(command_data)
            self.Actions.append(command_data)

    async def async_send_cmd(
        self, command, *, flow=None, node=None, port=None, data=None, wait_for_status=False
    ) -> Optional[dict]:
        """Send an action command to the Robot

        if wait_for_status is True, we assume the Robot will return a message"""
        command_data = {}
        if command:
            command_data["command"] = command

        if flow:
            command_data["flow"] = flow

        if node:
            command_data["node"] = node

        if port:
            command_data["port"] = port

        if data:
            command_data["data"] = data

        req_data = {"command_data": command_data}

        if (
            self.RobotName == DEVICE_NAME
            and hasattr(self, "spawner_client")
            and self.spawner_client is not None
        ):
            try:
                response = await asyncio.wait_for(
                    self.async_spawner_client.send_request(
                        COMMAND_HANDLER_MSG_TYPE, req_data, response_required=wait_for_status
                    ),
                    timeout=TIMEOUT_SEND_CMD_RESPONSE,
                )
                if wait_for_status:
                    return {"status": response}
            except asyncio.TimeoutError:
                return {"error": "Timeout"}
        else:
            command_data = pickle.dumps(command_data)
            self.Actions.append(command_data)

    def update_status(self, status: dict, db: str = "all"):
        """Update the Robot status in the database"""
        Robot.cls_update_status(self.name, status, db)

    def get_states(self):
        """Gets the states of the robot from its own configuration.
        When Robot groups are implemented it should merge with the group configuration"""
        try:
            states = Configuration(self.RobotName).get_param("states")
        except:
            states = {}
        return states

    def set_param(self, param: str, value, db: str = "all"):
        """Sets or updates a parameter of the robots"""
        self.Parameter[param].Value = value

    def set_fleet_param(self, param: str, value, create_if_missing: bool = True):
        """Sets or updates a parameter of the fleet robot"""
        self.fleet.set_robot_parameter(param, value, create_if_missing=create_if_missing)

    @classmethod
    def cls_update_status(cls, name: str, status: dict, db: str = "all"):
        """Class method to update the Robot status in the database
        This method reduces readings from the database compared to using Robot instance
        """

        to_send = {"Robot": {name: {"Status": status}}}
        if db in ["all", "global"]:
            MovaiDB("global").set(to_send)
        if db in ["all", "local"]:
            MovaiDB("local").set(to_send)

    @classmethod
    def cls_update_pulse(cls, name: str, pulse: dict) -> None:
        """Writes the pulse of a robot to the global database.

        Args:
            name (str): The name of the robot.
            pulse (dict): The fields of the pulse.

        """
        key = PULSE_KEY % name
        pipe = MovaiDB("global").db_write.pipeline()
        pipe.hmset(key, pulse)
        pipe.expire(key, PULSE_EXPIRE)
        pipe.execute()

    @classmethod
    def cls_get_names(cls) -> Dict[str, str]:
        """Gets the name of every robot of the fleet, from the global database.

        Returns:
            Dict[str, str]: The name of each robot, by robot id.

        """
        found = MovaiDB("global").find({"Robot": {"*": {"RobotName": "*"}}})
        # the name is part of the key, found gives it as the value of RobotName
        return {
            robot_id: fields.get("RobotName", "")
            for robot_id, fields in found.get("Robot", {}).items()
        }

    @classmethod
    def cls_get_signs_of_life(
        cls, names: List[str]
    ) -> Dict[str, Tuple[Optional[float], Optional[Dict[str, str]]]]:
        """Reads the status timestamp and the pulse of robots from the global database, at
        the same moment.

        Args:
            names (List[str]): The names of the robots, their ids.

        Returns:
            Dict[str, Tuple[Optional[float], Optional[Dict[str, str]]]]: By robot: the
                timestamp of its status, None if it has none, and the fields of its pulse,
                None if it sends none.

        """
        pipe = MovaiDB("global").db_read.pipeline(transaction=False)
        for name in names:
            pipe.hget(STATUS_KEY % name, "timestamp")
        for name in names:
            pipe.hgetall(PULSE_KEY % name)
        replies = pipe.execute(raise_on_error=False)

        signs = {}
        for name, timestamp, pulse in zip(names, replies, replies[len(names) :]):
            try:
                # the status is written by MovaiDB, which pickles each field of a hash
                timestamp = None if timestamp is None else pickle.loads(timestamp)
            except Exception:  # pylint: disable=broad-except
                timestamp = None
            if isinstance(pulse, dict) and pulse:
                pulse = {
                    field.decode("utf-8"): value.decode("utf-8") for field, value in pulse.items()
                }
            else:
                pulse = None
            signs[name] = (timestamp, pulse)
        return signs
