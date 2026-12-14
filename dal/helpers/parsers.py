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
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional, Protocol, Union, cast, Tuple

from movai_core_shared.logger import Log

from movai_core_shared.envvars import RAISE_FLOW_VALIDATION_ERRORS
from dal.exceptions import (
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
    # (flow ref, parameter name) of the flow parameters being resolved for a $(flow ...) found in
    # another flow parameter of the same flow, to report a reference cycle instead of recursing
    _flow_parameters_in_resolution = ContextVar("flow_parameters_in_resolution", default=())
    _FLOW_REFERENCE = re.compile(r"\$\(flow\s+([\w\.-]+)\)")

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

            if expression == temp_param:
                try:
                    # try to eval str as python literal ex.: "[1,2,3,4]"
                    return ast.literal_eval(expression)

                except (ValueError, SyntaxError):
                    return expression

            resolution_history.append((temp_param, expression))

        return expression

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

    def eval_config(self, _config: str, *__):
        """
        Returns the config expression evaluated
            $(<contex> <configuration name>.<parameter reference>)
            ex.: $(config name.var1.var2)

        Parameters:
            _config (str): <configuration name>.<parameter reference>

        Returns:
            output (any): the expression evaluated
        """

        from dal.models.scopestree import scopes

        _config_name, _config_param = _config.split(".", 1)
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

        output = obj.get_param(_config_param)

        return output

    def eval_param(
        self,
        param_name: str,
        default: str,
        instance: Union["Flow", "NodeInst", "Container"],
        node_name: str,
    ) -> any:
        """
        Returns the param expression evaluated or default
            ex.: $(param name)

        Parameters:
            param_name (str): reference to a parameter
            default (str): default value with parsing
            instance (NodeInst || Container): an instance
            node_name (str): node instance name (may be in the context of a subflow)

        Returns:
            output (any): the value of the parameter or the default
        """

        cls_name = type(instance).__name__
        if cls_name == "Flow":  # Flows don't have a node name
            if not instance.has_param(param_name):
                if RAISE_FLOW_VALIDATION_ERRORS:
                    raise UndefinedParamParameterError(
                        f'Parameter "{param_name}" is not defined in flow "{instance.ref}"'
                    )
                else:
                    self._log_validation_disabled_warning(
                        f'Parameter "{param_name}" is not defined in flow "{instance.ref}". '
                        f"Using default value."
                    )
                    return default
            instance = cast("Flow", instance)
            output = instance.get_param(param_name, self.context) or default
        elif cls_name in ["NodeInst", "Container"]:
            if not instance.has_param(param_name, node_name, self.context):
                if RAISE_FLOW_VALIDATION_ERRORS:
                    raise UndefinedParamParameterError(
                        f'Parameter "{param_name}" is not defined in '
                        f'"{node_name}" of flow "{instance.flow.ref}"'
                    )
                else:
                    self._log_validation_disabled_warning(
                        f'Parameter "{param_name}" is not defined in "{node_name}" '
                        f'of flow "{instance.flow.ref}". Using default value.'
                    )
                    return default
            output = instance.get_param(param_name, node_name, self.context) or default
        else:
            raise ValueError(f'Instance type "{cls_name}" not supported')

        return output

    def eval_var(self, reference: str, *__) -> Any:
        """
        Returns the var expression evaluated
            ex.: $(var robot.name)

            Parameters:
                reference (str): reference to
                 a parameter  <fleet or robot>.<parameter reference>

            Returns:
                output (any): the expression evaluated
        """

        from dal.models.var import Var
        from dal.movaidb import MovaiDB

        context, param_name, *__ = reference.split(".")
        robot_name = ""
        if context == "fleet":
            robot_name = list(MovaiDB("local").get({"Robot": "*"})["Robot"].keys())[0]

        output = Var(context, robot_name).get(param_name)

        if not output:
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
            # A parameter of a flow run directly references another parameter of that flow
            return self._eval_flow_in_flow_parameter(param_name, default, cast("Flow", instance))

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

        flow = instance.flow
        cls_name = type(instance).__name__
        flow_has_param = flow.has_param(param_name)

        # Check if the main flow has the parameter defined.
        if not flow_has_param:
            if not is_subflow or cls_name == "Container":
                # If this is the main flow and the parameter is not defined, raise an error
                # or
                # If a container tried to resolve a parameter that is not defined
                # in the main flow or itself, raise an error.
                if RAISE_FLOW_VALIDATION_ERRORS:
                    raise UndefinedFlowParameterError(
                        f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}"'
                    )

            value = default
        else:
            value = flow.get_param(param_name, context=self.context, is_subflow=is_subflow)

            if is_subflow:
                value = self._resolve_other_flow_references(
                    param_name, value, flow, instance, node_name
                )

            # Use the default value if the flow parameter is None
            if value is None:
                value = default

        if is_subflow:
            # instance is not in the main flow, check parent containers for the parameter value
            if cls_name not in ["NodeInst", "Container"]:
                msg = f'Instance type "{cls_name}" not supported'
                raise ValueError(msg)

            container_name, container = self._get_parent_container(node_name_arr)
            container_value = container.get_param(
                param_name,
                container_name,
                self.context,
                default_value=value,
            )

            # If the container has a value for the parameter, use it instead of the flow value
            # As this value is more specific to the node instance than the flow value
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

    @contextmanager
    def _resolving_flow_parameter(self, flow: "Flow", param_name: str):
        """Marks a flow parameter as being resolved; raises if it already is (a reference cycle)."""

        in_resolution = self._flow_parameters_in_resolution.get()
        if (flow.ref, param_name) in in_resolution:
            raise UndefinedFlowParameterError(
                f'Flow parameter "{param_name}" of flow "{flow.ref}" references itself'
            )
        token = self._flow_parameters_in_resolution.set(in_resolution + ((flow.ref, param_name),))
        try:
            yield
        finally:
            self._flow_parameters_in_resolution.reset(token)

    def _eval_flow_in_flow_parameter(self, param_name: str, default: str, flow: "Flow") -> Any:
        """Evaluates $(flow p) in a parameter of a flow that is run directly: p is a parameter of
        that same flow, as with $(param p).

        A flow parameter cannot reference itself here: in a subflow, "p": "$(flow p)" passes the
        value through to the parent flow, but a flow that is run directly has no parent.
        """

        if not flow.has_param(param_name):
            if RAISE_FLOW_VALIDATION_ERRORS:
                raise UndefinedFlowParameterError(
                    f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}"'
                )
            self._log_validation_disabled_warning(
                f'Flow parameter "{param_name}" is not defined in flow "{flow.ref}". '
                f"Returning unresolved value."
            )
            return default

        try:
            with self._resolving_flow_parameter(flow, param_name):
                value = flow.get_param(param_name, context=self.context)
        except UndefinedFlowParameterError:
            if RAISE_FLOW_VALIDATION_ERRORS:
                raise
            self._log_validation_disabled_warning(
                f'Flow parameter "{param_name}" of flow "{flow.ref}" references itself. '
                f"Returning unresolved value."
            )
            return default

        return default if value is None else value

    def _resolve_other_flow_references(
        self,
        param_name: str,
        value: Any,
        flow: "Flow",
        instance: Union["NodeInst", "Container"],
        node_name: str,
    ) -> Any:
        """Resolves the references to other parameters of a subflow in one of its parameters.

        For a subflow, Flow.get_param returns a parameter containing $(flow ...) unparsed. In
        parameter p, $(flow p) passes the value through to the parent flow and is resolved by
        _eval_flow. Any other $(flow q) is parameter q of the same subflow: it is resolved as
        `instance` resolves $(flow q), so a value bound by the parent container overrides the
        subflow's own, and then the rest of the value (e.g. a $(config ...) around it) is parsed.
        """

        if not isinstance(value, str):
            return value
        if not {m for m in self._FLOW_REFERENCE.findall(value) if m != param_name}:
            return value

        def resolve(match: "re.Match") -> str:
            if match.group(1) == param_name:
                return match.group(0)
            return str(self.eval_flow(match.group(1), match.group(0), instance, node_name))

        with self._resolving_flow_parameter(flow, param_name):
            value = self._FLOW_REFERENCE.sub(resolve, value)

        if self._has_unresolved_flow_reference(value):
            # Still passes p through to the parent flow: _eval_flow resolves it from there.
            return value

        return flow.parser.parse(param_name, value, "", flow, context=self.context)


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
