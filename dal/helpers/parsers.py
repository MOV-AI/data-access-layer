"""
   Copyright (C) Mov.ai  - All Rights Reserved
   Unauthorized copying of this file, via any medium is strictly prohibited
   Proprietary and confidential

   Developers:
   - Manuel Silva  (manuel.silva@mov.ai) - 2020
"""

import ast
import re
import os
import yaml
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional, Protocol, Union, cast, Tuple

from movai_core_shared.logger import Log

from movai_core_shared.envvars import RAISE_FLOW_VALIDATION_ERRORS
from dal.exceptions import (
    InvalidParameterReferenceError,
    UndefinedParameterError,
    UndefinedFlowParameterError,
    UndefinedConfigParameterError,
    UndefinedVarParameterError,
    UndefinedParamParameterError,
)

if TYPE_CHECKING:
    from dal.models.container import Container
    from dal.models.flow import Flow
    from dal.models.nodeinst import NodeInst
    from dal.models.configuration import Configuration


class ObjectWithName(Protocol):
    @property
    def name(self) -> str:
        ...


class ParamParser:
    """
    Parser for the node instance, container and flow parameters
    Supports configuration. parameters, var, flow and env variables
    """

    logger = Log.get_logger("ParamParser.mov.ai")
    _validation_disabled_warning_suppression_count = 0
    _validation_disabled_warning_logs = None
    # Only set inside memoize_flow_resolution(); a ContextVar keeps it out of
    # runtime parsing happening in other threads while a validation runs
    _flow_resolution_memo = ContextVar("flow_resolution_memo", default=None)
    # Keys of the parameters being resolved, to report a reference cycle instead of recursing
    _parameters_in_resolution = ContextVar("parameters_in_resolution", default=())

    __REGEX__ = r"\$\((param|config|var|flow)[^$)]+\)"

    def __init__(self, flow: "Flow"):
        self.mapping = {
            "config": self.eval_config,
            "param": self.eval_param,
            "var": self.eval_var,
            "flow": self.eval_flow,
        }
        self.flow = flow  # instance of a flow

        # context is required in order to the parse the expression $(flow varA) correctly
        # context is used to go up from a subflow instance to the main flow
        self.context = None

    @classmethod
    @contextmanager
    def suppress_validation_disabled_warnings(cls):
        """Temporarily suppress validation-disabled warnings from all parser instances."""

        cls._validation_disabled_warning_suppression_count += 1
        try:
            yield
        finally:
            cls._validation_disabled_warning_suppression_count -= 1

    @classmethod
    @contextmanager
    def memoize_flow_resolution(cls):
        """Resolve each $(flow ...) reference only once during one validation run.

        Documents are assumed not to change during the run.
        """

        token = cls._flow_resolution_memo.set({})
        try:
            yield
        finally:
            cls._flow_resolution_memo.reset(token)

    @classmethod
    @contextmanager
    def dedupe_validation_disabled_warnings(cls):
        """Dedupe validation-disabled warnings during one validation run."""

        cls._validation_disabled_warning_logs = set()
        try:
            yield
        finally:
            cls._validation_disabled_warning_logs = None

    def _log_validation_disabled_warning(self, message: str) -> None:
        if self._validation_disabled_warning_suppression_count:
            return

        warning_logs = (
            self._validation_disabled_warning_logs
            if self._validation_disabled_warning_logs is not None
            else set()
        )

        if message in warning_logs:
            return

        if self._validation_disabled_warning_logs is not None:
            self._validation_disabled_warning_logs.add(message)
        self.logger.warning("VALIDATION ERRORS DISABLED: %s", message)

    def _reference_error(
        self, error_cls: type, message: str, fallback: Any, fallback_desc: str
    ) -> Any:
        """Raises error_cls, or returns fallback when validation errors are disabled."""

        if RAISE_FLOW_VALIDATION_ERRORS:
            raise error_cls(message)
        self._log_validation_disabled_warning(f"{message}. {fallback_desc}")
        return fallback

    def parse(
        self,
        key: str,
        expression: str,
        node_name: str,
        instance: ObjectWithName,
        context: Optional[str] = None,
    ) -> Any:
        """
        Returns the parameter value. If the value is a valid expression, it is evaluated.

        Parameters:
            key (str): name of the requested parameter
            expression (str): the expression to be evaluated
                format: $(context reference)
            node_name (str): the node name
            instance (NodeInst || Container): an instance
            context (str): the context of the evaluation (main flow)

        Returns:
            output (str): the parameter value after evaluation
        """

        # Parameter values may be stored as any JSON type,
        # parse them as their string form, as node instance and container parameters are
        if not isinstance(expression, str):
            expression = str(expression)

        # support env vars
        expression = os.path.expandvars(expression)

        # assign a different context if needed
        self.context = context or self.flow.ref

        resolution_history = []

        while 1:
            temp_param = expression

            try:
                expression = re.sub(
                    self.__REGEX__,
                    lambda m: self.eval_reference(key, m.group(), instance, node_name),
                    expression,
                )
            except UndefinedParameterError as error:
                for previous, current in reversed(resolution_history):
                    error.add_resolution_step(
                        self._format_parse_step(key, previous, current, instance, node_name)
                    )
                raise

            # Stop when nothing changed, or when the same references are left: the next pass would
            # resolve them to the same values again and would grow forever.
            if expression == temp_param or self._references(expression) == self._references(
                temp_param
            ):
                try:
                    # try to eval str as python literal ex.: "[1,2,3,4]"
                    return ast.literal_eval(expression)

                except (ValueError, SyntaxError, TypeError):
                    return expression

            resolution_history.append((temp_param, expression))

    @classmethod
    def _references(cls, expression: str) -> set:
        """Returns the distinct references in an expression."""

        return {match.group() for match in re.finditer(cls.__REGEX__, expression)}

    def _format_owner(self, key: str, instance: ObjectWithName, node_name: str) -> str:
        """Format the parameter owner for parser error messages."""

        from dal.models.flow import Flow

        if isinstance(instance, Flow):
            return f'Flow "{instance.ref}" parameter "{key}"'

        return f'Flow "{self.flow.ref}" node "{node_name}" parameter "{key}"'

    def _format_reference_step(
        self, key: str, expression: str, instance: ObjectWithName, node_name: str
    ) -> str:
        """Format a reference lookup step for parser error messages."""

        return f'{self._format_owner(key, instance, node_name)} references "{expression}"'

    def _format_parse_step(
        self,
        key: str,
        previous: str,
        current: str,
        instance: ObjectWithName,
        node_name: str,
    ) -> str:
        """Format a parser replacement step for parser error messages."""

        return f'{self._format_owner(key, instance, node_name)} parsed "{previous}" to "{current}"'

    def eval_reference(
        self, key: str, expression: str, instance: ObjectWithName, node_name: str
    ) -> str:
        """
        Calls a specific function to evaluate the expression

        Parameters:
            key (str): name of the requested parameter
            expression (str): the expression to be evaluated
                format: $(context reference)
            instance (NodeInst || Container): an instance
            node_name (str): node instance name (may be in the context of a subflow)


        Returns:
            output (str): the parameter value after evaluation
        """
        output = expression

        try:
            # $(<context> <parameter reference>)
            # ex.: $(flow var_A)
            pattern = re.compile(rf"\$\(({'|'.join(self.mapping.keys())})\s+([\w\.-]+)\)")
            result = pattern.search(expression)

            if result is None:
                raise ValueError(f"Invalid expression, {expression}")
            # get the function to call from the mapping dict
            func = self.mapping[result.group(1)]

            # call
            output = func(result.group(2), expression, instance, node_name)

        except UndefinedParameterError as error:
            error.add_resolution_step(
                self._format_reference_step(key, expression, instance, node_name)
            )
            raise

        except ValueError as error:
            extra_info = f'in flow "{self.flow.ref}"'

            if self.context != self.flow.ref:
                extra_info = (
                    f'in subflow "{self.context}" in the context of the flow "{self.flow.ref}"'
                )

            from dal.models.flow import Flow

            if isinstance(instance, Flow):
                info = (
                    f'Error evaluating "{key}" with value "{expression}"'
                    f' of flow "{self.flow.ref}"'
                )
            else:
                info = (
                    f'Error evaluating "{key}" with value "{expression}"'
                    f' of node "{instance.name}" {extra_info}'
                )

            msg = f"{info}; {error}"

            self.logger.error(msg)

        return str(output)

    def eval_config(self, _config: str, expression: str, *__):
        """
        Returns the config expression evaluated
            $(<contex> <configuration name>.<parameter reference>)
            ex.: $(config name.var1.var2)

        Parameters:
            _config (str): <configuration name>.<parameter reference>
            expression (str): the whole reference, returned unresolved when it is malformed
                and validation errors are disabled

        Returns:
            output (any): the expression evaluated
        """

        from dal.models.scopestree import scopes

        _config_name, _, _config_param = _config.partition(".")
        if not _config_name or not _config_param:
            return self._reference_error(
                InvalidParameterReferenceError,
                f'Invalid configuration reference "{expression}", '
                f"expected $(config <configuration>.<key>)",
                expression,
                "Returning unresolved value.",
            )

        try:
            obj = cast("Configuration", scopes.from_path(_config_name, scope="Configuration"))

        except KeyError as exc:
            if RAISE_FLOW_VALIDATION_ERRORS:
                raise UndefinedConfigParameterError(
                    f"Configuration {_config_name} does not exist"
                ) from exc
            else:
                self._log_validation_disabled_warning(
                    f'Configuration "{_config_name}" does not exist. Using None.'
                )

                return None

        try:
            config = obj.get_value()
        except yaml.YAMLError as exc:
            error = self._describe_yaml_error(exc)
            return self._reference_error(
                UndefinedConfigParameterError,
                f'Configuration "{_config_name}" is not valid YAML: {error}',
                None,
                "Using None.",
            )

        output, reason = self._read_config_key(config, _config_param)
        if reason:
            return self._reference_error(
                UndefinedConfigParameterError,
                f'"{_config_param}" is not defined in configuration "{_config_name}": {reason}',
                None,
                "Using None.",
            )

        return output

    @classmethod
    def _read_config_key(cls, config: Any, key: str) -> Tuple[Any, Optional[str]]:
        """Returns the value of a key in the format a.b.c, and why it is not defined, if it isn't.

        Only mappings are walked: a key below a scalar or a list is not defined.
        """

        fields = key.split(".")
        for index, field in enumerate(fields):
            parent = ".".join(fields[:index])
            owner = f'"{parent}"' if parent else "the configuration"
            if not isinstance(config, dict):
                return None, f"{owner} {cls._describe_config_value(config)}, not a group of keys"
            if field not in config:
                return None, f'{owner} has no key "{field}"'
            config = config[field]

        return config, None

    @staticmethod
    def _describe_yaml_error(error: Exception) -> str:
        """Describes a YAML parsing error in one line, with its position when known."""

        problem = getattr(error, "problem", None)
        mark = getattr(error, "problem_mark", None)
        if not problem:
            return " ".join(str(error).split())
        if mark is None:
            return problem
        return f"{problem} (line {mark.line + 1}, column {mark.column + 1})"

    @staticmethod
    def _describe_config_value(value: Any) -> str:
        """Describes a configuration value that keys cannot be read from."""

        if value is None:
            return "is empty"
        if isinstance(value, list):
            return "is a list"
        shown = repr(value) if isinstance(value, str) else str(value)
        if len(shown) > 40:
            shown = f"{shown[:37]}..."
        return f"is the value {shown}"

    def eval_param(
        self,
        param_name: str,
        default: str,
        instance: Union["Flow", "NodeInst", "Container"],
        node_name: str,
        error_cls: type = UndefinedParamParameterError,
    ) -> any:
        """
        Returns the param expression evaluated or default
            ex.: $(param name)

        Parameters:
            param_name (str): reference to a parameter
            default (str): default value with parsing
            instance (NodeInst || Container): an instance
            node_name (str): node instance name (may be in the context of a subflow)
            error_cls (type): error raised for a flow parameter that is missing or references
                itself; eval_flow passes UndefinedFlowParameterError for $(flow p)

        Returns:
            output (any): the value of the parameter or the default
        """

        cls_name = type(instance).__name__
        if cls_name == "Flow":  # Flows don't have a node name
            flow = cast("Flow", instance)
            kind = "Flow parameter" if error_cls is UndefinedFlowParameterError else "Parameter"
            if not flow.has_param(param_name):
                return self._reference_error(
                    error_cls,
                    f'{kind} "{param_name}" is not defined in flow "{flow.ref}"',
                    default,
                    "Using default value.",
                )
            with self._resolving_parameter(("Flow", flow.ref, param_name)) as resolving:
                if not resolving:
                    return self._reference_error(
                        error_cls,
                        f'{kind} "{param_name}" of flow "{flow.ref}" references itself',
                        default,
                        "Returning unresolved value.",
                    )
                if len(node_name.split("__")) > 1:
                    # In a subflow, the parent container binding overrides the subflow value
                    output = self._eval_flow(param_name, default, flow, node_name)
                else:
                    output = flow.get_param(param_name, self.context, node_name=node_name)
            if output is None:
                output = default
        elif cls_name in ["NodeInst", "Container"]:
            if not instance.has_param(param_name, node_name, self.context):
                return self._reference_error(
                    UndefinedParamParameterError,
                    f'Parameter "{param_name}" is not defined in '
                    f'"{node_name}" of flow "{instance.flow.ref}"',
                    default,
                    "Using default value.",
                )
            resolution_key = (cls_name, instance.flow.ref, self.context, node_name, param_name)
            with self._resolving_parameter(resolution_key) as resolving:
                if not resolving:
                    return self._reference_error(
                        UndefinedParamParameterError,
                        f'Parameter "{param_name}" of "{node_name}" in flow '
                        f'"{instance.flow.ref}" references itself',
                        default,
                        "Returning unresolved value.",
                    )
                output = instance.get_param(param_name, node_name, self.context)
            # A parameter set to a falsy value such as 0 or False is defined
            if output is None:
                output = default
        else:
            raise ValueError(f'Instance type "{cls_name}" not supported')

        return output

    def eval_var(self, reference: str, expression: str, *__) -> Any:
        """
        Returns the var expression evaluated
            ex.: $(var robot.name)

            Parameters:
                reference (str): reference to
                 a parameter  <fleet or robot>.<parameter reference>
                expression (str): the whole reference, returned unresolved when it is
                    malformed and validation errors are disabled

            Returns:
                output (any): the expression evaluated
        """

        from dal.models.var import SCOPES, Var
        from dal.movaidb import MovaiDB

        context, _, param_name = reference.partition(".")
        # scopes are case-insensitive, as in Var
        context = context.lower()
        # only the first field after the scope names the var, as before
        param_name = param_name.split(".")[0]
        if not context or not param_name:
            return self._reference_error(
                InvalidParameterReferenceError,
                f'Invalid var reference "{expression}", expected $(var <scope>.<name>)',
                expression,
                "Returning unresolved value.",
            )
        if context not in SCOPES:
            return self._reference_error(
                InvalidParameterReferenceError,
                f'Invalid var reference "{expression}": "{context}" is not a valid scope, '
                f"choose between: {', '.join(SCOPES)}",
                expression,
                "Returning unresolved value.",
            )

        robot_name = ""
        if context == "fleet":
            robots = (MovaiDB("local").get({"Robot": "*"}) or {}).get("Robot") or {}
            if not robots:
                return self._reference_error(
                    UndefinedVarParameterError,
                    f'Cannot read fleet var "{param_name}": no robot is defined locally',
                    None,
                    "Using None.",
                )
            robot_name = next(iter(robots))

        output = Var(context, robot_name).get(param_name)

        # A var set to a falsy value such as 0 or False is defined
        if output is None:
            if RAISE_FLOW_VALIDATION_ERRORS:
                raise UndefinedVarParameterError(
                    f'"{param_name}" does not exist in Var "{context}"'
                )
            else:
                self._log_validation_disabled_warning(
                    f'"{param_name}" does not exist in Var "{context}". Using None.'
                )
                return None

        return output

    @staticmethod
    def _has_unresolved_flow_reference(value: Any) -> bool:
        """Returns whether a parsed value still contains a flow reference."""

        return isinstance(value, str) and re.search(r"\$\(flow\s+[\w\.-]+\)", value) is not None

    @staticmethod
    def container_binding(
        container: "Container", param_name: str, container_name: str, context: str
    ) -> Any:
        """Returns the value a container binds a parameter of its subflow to, or None when the
        subflow value is kept: the container does not bind it, or binds it to a value that
        resolves to None, such as "None".
        """

        if param_name not in container.Parameter:
            return None
        return container.get_param(param_name, container_name, context)

    def _get_parent_container(self, node_name_arr: list) -> Tuple[str, "Container"]:
        """Returns the nearest parent container for a node path."""

        container_name = "__".join(node_name_arr[:-1])
        container = self.flow.get_container(container_name, self.context)
        assert container is not None, f"Container {container_name} not found"
        return container_name, container

    def eval_flow(
        self,
        param_name: str,
        default: str,
        instance: Union["NodeInst", "Container"],
        node_name: str,
    ) -> any:
        """
        Returns the flow expression evaluated
            ex.: $(flow myvar)

            Parameters:
                param_name (str): reference to a parameter
                default (str): default value with parsing
                instance (NodeInst || Container): an instance
                node_name (str): node instance name (may be in the context of a subflow)

            Returns:
                output (any): the expression evaluated
        """

        if type(instance).__name__ == "Flow":
            if len(node_name.split("__")) == 1:
                # $(flow p) in a parameter of a flow run directly:
                # p is a parameter of this flow, as $(param p)
                return self.eval_param(
                    param_name, default, instance, node_name, error_cls=UndefinedFlowParameterError
                )
            # $(flow p) in a parameter of a subflow: resolved as the node at node_name resolves it
            with self._resolving_parameter(("Flow", instance.ref, param_name)) as resolving:
                if not resolving:
                    return self._reference_error(
                        UndefinedFlowParameterError,
                        f'Flow parameter "{param_name}" of flow "{instance.ref}" references itself',
                        default,
                        "Returning unresolved value.",
                    )
                return self._eval_flow(param_name, default, instance, node_name)

        # Ensure that flow resolution memoization is initialized
        memo = self._flow_resolution_memo.get()
        if memo is None:
            # If memoization is not initialized, fall back to direct evaluation.
            return self._eval_flow(param_name, default, instance, node_name)

        # The result only depends on the flow holding the instance and its parent container path,
        # so every instance in the same subflow shares the resolution of a reference.
        memo_key = (
            self.context,
            instance.flow.ref,
            "__".join(node_name.split("__")[:-1]),
            type(instance).__name__,
            param_name,
            default,
        )
        if memo_key in memo:
            cached = memo[memo_key]
            if isinstance(cached, UndefinedParameterError):
                raise type(cached)(cached.message, cached.resolution_path)
            return cached

        try:
            memo[memo_key] = self._eval_flow(param_name, default, instance, node_name)
        except UndefinedParameterError as error:
            # Snapshot the error, callers add their own resolution steps to it as it propagates
            memo[memo_key] = type(error)(error.message, error.resolution_path)
            raise

        return memo[memo_key]

    def _eval_flow(
        self,
        param_name: str,
        default: str,
        instance: Union["NodeInst", "Container"],
        node_name: str,
    ) -> any:
        """Evaluates a flow expression, see eval_flow."""

        node_name_arr = node_name.split("__")
        # Check if this is the main flow or a subflow
        is_subflow = len(node_name_arr) > 1

        cls_name = type(instance).__name__
        flow = instance if cls_name == "Flow" else instance.flow

        if not is_subflow:
            value = self._eval_flow_default(param_name, default, flow, cls_name, node_name)
        else:
            # instance is not in the main flow, check parent containers for the parameter value
            if cls_name not in ["NodeInst", "Container", "Flow"]:
                msg = f'Instance type "{cls_name}" not supported'
                raise ValueError(msg)

            container_name, container = self._get_parent_container(node_name_arr)
            # A value bound by the parent container is more specific than the flow value
            value = self.container_binding(container, param_name, container_name, self.context)
            if value is None:
                value = self._eval_flow_default(param_name, default, flow, cls_name, node_name)
                container_value = container.get_param(
                    param_name,
                    container_name,
                    self.context,
                    default_value=value,
                )
                value = value if container_value is None else container_value

        # If the value is None or still contains an unresolved flow reference,
        # it means the parameter is not defined in the flow or its parent container
        # so we raise an error
        if value is None or self._has_unresolved_flow_reference(value):
            if RAISE_FLOW_VALIDATION_ERRORS:
                raise UndefinedFlowParameterError(
                    f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}"'
                )
            else:
                self._log_validation_disabled_warning(
                    f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}". Returning unresolved value.'
                )
                return value

        return value

    def _eval_flow_default(
        self, param_name: str, default: str, flow: "Flow", cls_name: str, node_name: str
    ) -> Any:
        """Returns the value a flow gives to one of its parameters"""

        is_subflow = len(node_name.split("__")) > 1

        # Check if the main flow has the parameter defined.
        if not flow.has_param(param_name):
            if not is_subflow or cls_name == "Container":
                # If this is the main flow and the parameter is not defined, raise an error
                # or
                # If a container tried to resolve a parameter that is not defined
                # in the main flow or itself, raise an error.
                if RAISE_FLOW_VALIDATION_ERRORS:
                    raise UndefinedFlowParameterError(
                        f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}"'
                    )
            return default

        value = flow.get_param(
            param_name, context=self.context, is_subflow=is_subflow, node_name=node_name
        )

        # Use the default value if the flow parameter is None
        return default if value is None else value

    @contextmanager
    def _resolving_parameter(self, key: tuple):
        """Marks a parameter as being resolved while in the block.
        Detects if the parameter references itself, directly or indirectly,
        to prevent infinite recursion and raise a relevant error if detected rather than RecursionError.

        Yields False, without marking it, if it already is: the parameter references itself,
        directly or through other parameters.
        """

        in_resolution = self._parameters_in_resolution.get()
        if key in in_resolution:
            yield False
            return
        token = self._parameters_in_resolution.set(in_resolution + (key,))
        try:
            yield True
        finally:
            self._parameters_in_resolution.reset(token)


def get_string_from_template(template: str, task_entry: object) -> str:
    """Applies a task entry into a template"""

    if not isinstance(template, str):
        return ""

    def _replacer(match):
        from dal.models.scopestree import scopes

        try:
            template, enum = match[1].split(".")
            return str(
                scopes().SharedDataEntry[task_entry.SharedData[template].ID].Field[enum].Value
            )
        except Exception:  # pylint: disable=broad-except
            # ValueError from split/unpack
            # or another from somewhere
            # return the original value
            return match[0]

    return re.sub(r"\{(.*?)\}", _replacer, template)
