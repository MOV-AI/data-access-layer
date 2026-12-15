"""
Copyright (C) Mov.ai  - All Rights Reserved
Unauthorized copying of this file, via any medium is strictly prohibited
Proprietary and confidential
"""

import time

from dal.scopes.package import Package
from dal.scopes.flow import Flow
from dal.scopes.node import Node
from dal.scopes.scope import Scope
from dal.models.flow import Flow as ModelFlow
from dal.exceptions import (
    InvalidParameterReferenceError,
    UndefinedConfigParameterError,
    UndefinedFlowParameterError,
    UndefinedParameterError,
    UndefinedParamParameterError,
    UndefinedVarParameterError,
)
from typing import Callable, List, Dict, Optional, Set, Tuple
from pydantic import BaseModel, ConfigDict
from dal.validation.issues import (
    MissingReferencedParameter,
    ProjIssue,
    DuplicatedMob,
    MissingMob,
    Severity,
    NonMatchingLinkPorts,
    MissingFlowInstance,
    MissingNodeInstance,
    MissingNodePort,
)
from movai_core_shared.logger import Log
import json
import re

LOGGER = Log.get_logger("ProjectValidator")

# Scopes to validate (same as mobtest METADATA_FOLDERS_NAME)
VALIDATED_SCOPES = [
    "Annotation",
    "Callback",
    "Configuration",
    "GraphicScene",
    "Layout",
    "Flow",
    "Node",
    "SharedDataEntry",
    "SharedDataTemplate",
    "TaskTemplate",
]

# Scopes whose documents are read or checked for existence during validation
INDEXED_SCOPES = ["Flow", "Node"]


class Summary(BaseModel):
    """Summary of validation results."""

    total_issues: int
    error_count: int
    warning_count: int
    scopes_checked: List[str]


class ProjectIssue(BaseModel):
    """Base class for project validation issues."""

    category: str
    iss_type: str
    severity: Severity
    msg: str
    json_path: str
    document_type: str
    document_name: str
    line_start: Optional[int] = None

    def __str__(self):
        return f"[{self.severity.name}] {self.category} - {self.iss_type}: {self.msg} (Line: {self.line_start})"


class ProjectValidationResult(BaseModel):
    """Result structure for usage search.

    Format:
    {
        "summary": {
            "total_issues": int,
            "errors_count": int,
            "warnings_count": int,
            "scopes_checked": List[str]
        },
        "issues": List[ProjectIssue]
    }
    """

    # To allow for ProjIssue instances in the issues list
    model_config = ConfigDict(arbitrary_types_allowed=True)

    summary: Summary
    issues: List[ProjectIssue]


class MissingFlowTemplateExc(Exception):
    """Raised when a flow template is not found."""


class MissingNodeTemplateExc(Exception):
    """Raised when a node template is not found."""


class MissingFlowInstanceExc(Exception):
    """Raised when a flow instance is not found.

    Attributes:
        flow (str): Flow where the instance is missing.
        expected_instance (str): Instance missing.

    """

    def __init__(self, flow: str, expected_instance: str):
        self.flow = flow
        self.expected_instance = expected_instance


class MissingNodeInstanceExc(Exception):
    """Raised when a node instance is not found.

    Attributes:
        flow (str): Flow where the instance is missing.
        expected_instance (str): Instance missing.

    """

    def __init__(self, flow: str, expected_instance: str):
        self.flow = flow
        self.expected_instance = expected_instance


class ProjectValidator:
    """
    Validates all movai project data according to:
    - No duplicate MOB names across workspace
    - For each Flow, check that all referenced Flows/Nodes exist in the project
    - For each Link, validate instances exist and ports are compatible
    """

    def __init__(self):
        """
        Initialize the ProjectValidator.
        """
        self.issues: List[ProjIssue] = []
        # Cache of all objects by scope: {"Flow": {"name1", "name2"}, "Node": {...}}
        self._objects_by_scope: Dict[str, Set[str]] = {}
        # Cache loaded Flow dictionaries to avoid repeated DAL fetches.
        self._flow_dict_cache: Dict[str, dict] = {}
        # Cache loaded Node dictionaries to locate template parameter lines.
        self._node_dict_cache: Dict[str, dict] = {}
        # Cache JSON path line indexes by loaded document object.
        self._json_path_line_cache: Dict[int, Dict[Tuple[str, ...], int]] = {}
        self._link_validator: Optional["LinkValidator"] = None

    def _get_flow_dict(self, flow_ref: str) -> dict:
        """Get flow dict with in-memory cache."""
        if flow_ref not in self._flow_dict_cache:
            self._flow_dict_cache[flow_ref] = Flow(flow_ref).get_dict()
        return self._flow_dict_cache[flow_ref]

    def _get_node_dict(self, node_ref: str) -> dict:
        """Get node dict with in-memory cache."""
        if node_ref not in self._node_dict_cache:
            self._node_dict_cache[node_ref] = Node(node_ref).get_dict()
        return self._node_dict_cache[node_ref]

    def _get_link_validator(self) -> "LinkValidator":
        """Get a reusable link validator for this validation run."""

        if self._link_validator is None:
            self._link_validator = LinkValidator(
                objects_by_scope=self._objects_by_scope,
                get_flow_dict=self._get_flow_dict,
                get_node_dict=self._get_node_dict,
                line_lookup=self._find_json_path_line,
                logger=LOGGER,
            )
        return self._link_validator

    def validate(self) -> ProjectValidationResult:
        """
        Validate the project data.

        Returns:
            ProjectValidationResult: The result of the project validation, including issues found.
        """
        with Scope.batch_reads():
            self.build_object_cache()
            return self._validate()

    def _validate(self) -> ProjectValidationResult:
        """Validate the project data, see validate."""
        from dal.helpers.parsers import ParamParser

        LOGGER.info("Starting project validation")
        start_time = time.perf_counter()
        self._link_validator = None
        self._json_path_line_cache.clear()

        # Run validations
        self._check_duplicates()

        flow_refs = self._objects_by_scope.get("Flow", set())
        runnable_flow_refs = [
            flow_ref for flow_ref in sorted(flow_refs) if self._flow_has_start_connection(flow_ref)
        ]

        checked_flows = set()
        checked_contexts = set()

        with ParamParser.suppress_validation_disabled_warnings(), ParamParser.memoize_flow_resolution():
            for root_flow_ref in runnable_flow_refs:
                for flow_ref, flow_path in self.collect_flow_contexts(root_flow_ref):
                    context_key = (root_flow_ref, flow_ref, flow_path)
                    if context_key in checked_contexts:
                        continue

                    checked_contexts.add(context_key)
                    self.issues.extend(
                        self.check_flow(
                            flow_ref,
                            context=root_flow_ref,
                            node_prefix=flow_path,
                            checked_flows=checked_flows,
                        )
                    )

            unreachable_flows = set(flow_refs) - checked_flows
            for flow_ref in unreachable_flows:
                unreachable_flow_issues = self.check_flow(
                    flow_ref, validate_parameters=False, checked_flows=checked_flows
                )

                self.issues.extend(unreachable_flow_issues)

        # Build summary
        error_count = sum(1 for issue in self.issues if issue.severity == Severity.ERROR)
        warning_count = sum(1 for issue in self.issues if issue.severity != Severity.ERROR)

        LOGGER.info(
            f"Validation complete: {error_count} errors, {warning_count} warnings, took {time.perf_counter() - start_time:.2f} seconds"
        )

        return ProjectValidationResult(
            summary=Summary(
                total_issues=len(self.issues),
                error_count=error_count,
                warning_count=warning_count,
                scopes_checked=VALIDATED_SCOPES,
            ),
            issues=[
                ProjectIssue(
                    category=issue.category,
                    iss_type=issue.iss_type,
                    severity=issue.severity,
                    msg=issue.msg,
                    json_path=getattr(issue, "json_path", "N/A"),
                    document_type=getattr(issue, "document_type", "Unknown"),
                    document_name=getattr(issue, "document_name", "Unknown"),
                    line_start=getattr(issue, "line_start", None),
                )
                for issue in self.issues
            ],
        )

    def build_object_cache(self):
        """Build a cache of all objects in workspace by scope."""
        for scope_name in INDEXED_SCOPES:
            try:
                self._objects_by_scope[scope_name] = Scope.names(scope_name)
            except Exception as e:
                LOGGER.warning(f"Error listing scope {scope_name}: {e}")
                self._objects_by_scope[scope_name] = set()

    def _check_duplicates(self):
        """
        Check for duplicate names across workspace.

        In Redis/DAL, duplicates within any workspace shouldn't exist
        We check for duplicates in the packages information stored in the local db
        """
        LOGGER.info("Checking for duplicate names across workspace")

        # Get all objects from the package data
        all_packages_sys = Package.get_packagedata()

        # Track objects by scope and name to find duplicates
        # Structure: {scope: {object_name: [(workspace1, package1), (workspace2, package2), ...]}}
        objects_by_scope_and_name: Dict[str, Dict[str, List[Tuple[str, str]]]] = {}
        # Extract objects from each workspace and organize them by scope and name
        for workspace_name, workspace_struct in all_packages_sys.Workspaces.items():
            packages_dict = (
                workspace_struct.Packages if hasattr(workspace_struct, "Packages") else {}
            )

            for package_name, package_struct in packages_dict.items():
                package_entry = (
                    package_struct.Value if isinstance(package_struct.Value, dict) else {}
                )
                # Extract scope lists from "data" sub-dict
                scopes_dict = package_entry.get("data", {})
                for scope, objects_list in scopes_dict.items():
                    if not isinstance(objects_list, list):
                        continue
                    if scope not in objects_by_scope_and_name:
                        objects_by_scope_and_name[scope] = {}

                    for obj_name in objects_list:
                        if obj_name not in objects_by_scope_and_name[scope]:
                            objects_by_scope_and_name[scope][obj_name] = []
                        objects_by_scope_and_name[scope][obj_name].append(
                            (workspace_name, package_name)
                        )

        # Check for duplicates within each scope across all workspaces
        for scope, objects_dict in objects_by_scope_and_name.items():
            for obj_name, packages_list in objects_dict.items():
                if len(packages_list) > 1:
                    issue = DuplicatedMob(
                        json_path=f"{obj_name}.json",
                        msg=f"Duplicate MOB name '{obj_name}' found in packages: {', '.join(sorted([f'{ws}/{pkg}' for ws, pkg in packages_list]))}",
                        document_type=scope,
                        document_name=obj_name,
                    )
                    self.issues.append(issue)

    @staticmethod
    def _join_node_path(prefix: str, name: str) -> str:
        """Join a subflow container path and local node/container name."""

        return f"{prefix}__{name}" if prefix else name

    @staticmethod
    def _link_path_root_instance(path: str) -> Optional[str]:
        """Return the local flow instance referenced by a link path."""

        if not path or path == "start/start/start":
            return None

        return path.split("/", 1)[0].split("__", 1)[0]

    @staticmethod
    def _local_flow_instances(flow_content: dict) -> Set[str]:
        """Return node and container instance names in a flow."""

        return set(flow_content.get("NodeInst", {})) | set(flow_content.get("Container", {}))

    @staticmethod
    def _has_reachable_exposed_port(ports: object) -> bool:
        """Return whether exposed ports can act as flow entry points."""

        if not isinstance(ports, list):
            return False

        return any(isinstance(port, str) and port.rsplit("/", 1)[-1] == "in" for port in ports)

    @classmethod
    def _exposed_port_roots(cls, flow_content: dict) -> Set[str]:
        """Return local instances that should be considered reachable via exposed ports."""

        roots = set()
        node_insts = flow_content.get("NodeInst", {})
        containers = flow_content.get("Container", {})

        for template_name, exposed_ports in flow_content.get("ExposedPorts", {}).items():
            if not isinstance(exposed_ports, dict):
                continue

            exposed_names = set(exposed_ports)

            for instance_name, ports in exposed_ports.items():
                if instance_name in node_insts or instance_name in containers:
                    if cls._has_reachable_exposed_port(ports):
                        roots.add(instance_name)

            for container_name, container_data in containers.items():
                if (
                    container_data.get("ContainerFlow") == template_name
                    or container_data.get("ContainerLabel") == template_name
                    or container_data.get("ContainerFlow") in exposed_names
                    or container_data.get("ContainerLabel") in exposed_names
                ):
                    exposed_ports_for_container = exposed_ports.get(
                        container_name,
                        exposed_ports.get(
                            container_data.get("ContainerFlow"),
                            exposed_ports.get(container_data.get("ContainerLabel"), []),
                        ),
                    )
                    if cls._has_reachable_exposed_port(exposed_ports_for_container):
                        roots.add(container_name)

        return roots

    def _reachable_flow_instances(self, flow_content: dict) -> Set[str]:
        """Return instances reachable from start or from exposed ports."""

        instances = self._local_flow_instances(flow_content)
        reachable = set()
        roots = self._exposed_port_roots(flow_content)
        links = flow_content.get("Links", {})
        adjacency = {instance: set() for instance in instances}

        for link_data in links.values():
            from_path = link_data.get("From", "")
            to_path = link_data.get("To", "")
            from_instance = self._link_path_root_instance(from_path)
            to_instance = self._link_path_root_instance(to_path)

            if from_path == "start/start/start":
                if to_instance in instances:
                    roots.add(to_instance)
                continue

            if from_instance in instances and to_instance in instances:
                adjacency[from_instance].add(to_instance)

        pending = [root for root in roots if root in instances]
        while pending:
            instance = pending.pop()
            if instance in reachable:
                continue

            reachable.add(instance)
            pending.extend(adjacency.get(instance, set()) - reachable)

        return reachable

    def _flow_has_start_connection(self, flow_ref: str) -> bool:
        """Return whether a flow has a launchable start node, matching FlowMonitor."""

        try:
            flow = Flow(flow_ref)
            start_nodes = flow.get_start_nodes()
        except Exception as e:
            LOGGER.debug(f"Error loading flow {flow_ref} to check start connection: {e}")
            return self._flow_has_structural_start_connection(flow_ref)

        for node in start_nodes:
            try:
                if flow.full.NodeInst[node].is_node_to_launch:
                    return True
            except Exception as e:
                LOGGER.debug(
                    f"Could not determine launch status for start node {node} in flow {flow_ref}: {e}"
                )
                return True

        return False

    def _flow_has_structural_start_connection(self, flow_ref: str) -> bool:
        """Return whether flow metadata declares at least one start link target."""

        try:
            flow_data = self._get_flow_dict(flow_ref)
        except Exception as e:
            LOGGER.debug(f"Error loading flow {flow_ref} to check structural start link: {e}")
            return False

        flow_content = flow_data.get("Flow", {}).get(flow_ref, {})
        return any(
            link_data.get("From") == "start/start/start"
            and self._link_path_root_instance(link_data.get("To", ""))
            for link_data in flow_content.get("Links", {}).values()
        )

    @staticmethod
    def _join_flow_path(parent_path: str, container_name: str) -> str:
        """Join a parent container path and child container name."""

        return f"{parent_path}__{container_name}" if parent_path else container_name

    def collect_flow_contexts(
        self, flow_ref: str, flow_path: str = "", ancestors: Optional[Set[str]] = None
    ) -> List[Tuple[str, str]]:
        """
        Collect a flow and all subflows referenced by its containers with their mount paths.
        """

        ancestors = ancestors or set()
        if flow_ref in ancestors:
            return []

        ancestors.add(flow_ref)
        flow_contexts = [(flow_ref, flow_path)]

        try:
            flow_data = self._get_flow_dict(flow_ref)
        except Exception as e:
            LOGGER.error(f"Error loading flow {flow_ref}: {e}")
            return flow_contexts

        flow_content = flow_data.get("Flow", {}).get(flow_ref, {})
        for container_name, container_data in flow_content.get("Container", {}).items():
            subflow_ref = container_data.get("ContainerFlow")
            if not subflow_ref or subflow_ref in ancestors:
                continue

            if not self.object_exists("Flow", subflow_ref):
                continue

            flow_contexts.extend(
                self.collect_flow_contexts(
                    subflow_ref,
                    self._join_flow_path(flow_path, container_name),
                    set(ancestors),
                )
            )

        return flow_contexts

    @staticmethod
    def _is_dynamic_param(value: object) -> bool:
        """Check if a parameter value has references, the only values that can fail to resolve."""
        return value is not None and "$(" in str(value)

    @staticmethod
    def _get_param_value(params: object, param_key: str) -> object:
        """Return the Value of a parameter in a model Parameter dict, or None if undefined."""
        try:
            return params[param_key].Value
        except KeyError:
            return None

    @staticmethod
    def _issue_instance_name(issue: ProjIssue) -> Optional[str]:
        """Extract the flow-local instance name from node/container issue messages."""

        match = re.search(r"(?:Node instance|Container|instance) '([^']+)'", issue.msg)
        if not match:
            return None

        return match.group(1).split("__", 1)[0]

    @staticmethod
    def _issue_link_id(issue: ProjIssue) -> Optional[str]:
        """Extract a link id from link validation issue messages."""

        match = re.search(r"\blink ([^\s]+)", issue.msg, flags=re.IGNORECASE)
        return match.group(1) if match else None

    def _link_issue_is_unreachable(
        self,
        issue: ProjIssue,
        flow_ref: str,
        flow_data: dict,
        flow_content: dict,
        reachable: Set[str],
    ) -> bool:
        """Return whether a link issue belongs to an unreachable path."""

        if issue.iss_type not in {
            "Missing flow instance referenced by link",
            "Missing node instance referenced by link",
            "Missing Node port",
            "Non matching link ports",
        }:
            return False

        link_id = self._issue_link_id(issue)
        link_data = flow_content.get("Links", {}).get(link_id)
        if not link_data:
            return False

        from_path = link_data.get("From", "")
        if from_path == "start/start/start":
            return False

        local_instances = self._local_flow_instances(flow_content)
        from_instance = self._link_path_root_instance(from_path)
        if from_instance in local_instances:
            return from_instance not in reachable

        from_line = self._find_json_path_line(
            flow_data, ["Flow", flow_ref, "Links", link_id, "From"]
        )
        return issue.line_start == from_line

    def _downgrade_unreachable_issues(
        self,
        flow_ref: str,
        flow_data: dict,
        flow_content: dict,
        flow_issues: List[ProjIssue],
    ) -> None:
        """Mark issues in unreachable node/container paths as warnings."""

        reachable = self._reachable_flow_instances(flow_content)
        local_instances = self._local_flow_instances(flow_content)

        for issue in flow_issues:
            issue_instance = self._issue_instance_name(issue)
            if issue_instance in local_instances and issue_instance not in reachable:
                issue.severity = Severity.NORMAL
                continue

            if self._link_issue_is_unreachable(issue, flow_ref, flow_data, flow_content, reachable):
                issue.severity = Severity.NORMAL

    def _check_flow_parameters(
        self, flow_ref: str, context: Optional[str] = None, node_prefix: str = ""
    ) -> List[ProjIssue]:
        """
        Check parameter expressions in a specific flow using the runtime parser.
        """
        flow_issues = []
        parser_context = context or flow_ref

        try:
            flow_data = self._get_flow_dict(flow_ref)

            if "Flow" not in flow_data or flow_ref not in flow_data["Flow"]:
                return flow_issues  # Flow not found, no issues to report

            flow_content = flow_data["Flow"][flow_ref]
            flow = ModelFlow(flow_ref)

            if "Container" in flow_content:
                for container_name, container_data in flow_content["Container"].items():
                    try:
                        container = flow.get_container(container_name, flow_ref)
                    except Exception as error:
                        # Container does not exist, which is caught in _check_nodes_flows_ref_in_flow,
                        # so we skip parameter checks for this container
                        continue

                    for param_key in container_data.get("Parameter", {}):
                        # Only dynamic parameters containing "$(" need to be checked
                        if not self._is_dynamic_param(
                            self._get_param_value(container.Parameter, param_key)
                        ):
                            continue
                        try:
                            container.get_param(
                                param_key,
                                self._join_node_path(node_prefix, container_name),
                                parser_context,
                            )
                        except UndefinedParameterError as error:
                            if isinstance(error, UndefinedVarParameterError):
                                # Flow vars are runtime-scoped and can be created by nodes during execution;
                                # they cannot be statically checked before runtime, but should raise an error during runtime parsing.
                                continue
                            line_num = self._find_json_path_line(
                                flow_data,
                                [
                                    "Flow",
                                    flow_ref,
                                    "Container",
                                    container_name,
                                    "Parameter",
                                    param_key,
                                    "Value",
                                ],
                            )
                            flow_issues.append(
                                self._make_missing_parameter_issue(
                                    flow_ref=flow_ref,
                                    owner_type="Container",
                                    owner_name=container_name,
                                    param_key=param_key,
                                    error=error,
                                    line_start=line_num,
                                )
                            )

            # Check NodeInst for parameter references
            if "NodeInst" in flow_content:
                for node_inst_name in flow_content["NodeInst"]:
                    try:
                        # Only local instances are checked, so there is no need to build flow.full
                        node_inst = flow.NodeInst[node_inst_name]
                        node_template = node_inst.node_template
                        param_names = set(node_inst.Parameter.keys())
                        template_params = set(node_template.Parameter.keys())

                        # Params only in template (not defined in node instance)
                        params_defined_in_template = template_params - param_names

                        param_names.update(template_params)
                    except Exception as error:
                        continue

                    for param_key in sorted(param_names):
                        # The instance value falls back to the template value, so check both
                        if not (
                            self._is_dynamic_param(
                                self._get_param_value(node_inst.Parameter, param_key)
                            )
                            or self._is_dynamic_param(
                                self._get_param_value(node_template.Parameter, param_key)
                            )
                        ):
                            continue
                        try:
                            node_inst.get_param(
                                param_key,
                                self._join_node_path(node_prefix, node_inst_name),
                                parser_context,
                            )
                        except UndefinedParameterError as error:
                            if isinstance(error, UndefinedVarParameterError):
                                continue
                            is_template_param = param_key in params_defined_in_template
                            document_type = "Node" if is_template_param else "Flow"
                            document_name = node_inst.Template if is_template_param else flow_ref
                            json_path = f"{document_name}.json"
                            line_num = (
                                self._find_template_param_line(node_inst.Template, param_key)
                                if is_template_param
                                else self._find_json_path_line(
                                    flow_data,
                                    [
                                        "Flow",
                                        flow_ref,
                                        "NodeInst",
                                        node_inst_name,
                                        "Parameter",
                                        param_key,
                                        "Value",
                                    ],
                                )
                            )
                            flow_issues.append(
                                self._make_missing_parameter_issue(
                                    flow_ref=flow_ref,
                                    owner_type="Node instance",
                                    owner_name=node_inst_name,
                                    param_key=param_key,
                                    error=error,
                                    line_start=line_num,
                                    json_path=json_path,
                                    document_type=document_type,
                                    document_name=document_name,
                                )
                            )

            # Check Flow parameters
            # In a subflow, the container that holds it in the context flow
            parent_container = (
                flow.get_container(node_prefix, parser_context) if node_prefix else None
            )
            for param_key in flow_content.get("Parameter", {}):
                if not self._is_dynamic_param(self._get_param_value(flow.Parameter, param_key)):
                    continue
                if self._is_bound_by_container(
                    parent_container, param_key, node_prefix, parser_context
                ):
                    # The container binds the parameter, so the subflow value is not used here
                    continue
                try:
                    flow.get_param(
                        param_key,
                        parser_context,
                        is_subflow=bool(node_prefix),
                        node_name=self._join_node_path(node_prefix, ""),
                    )
                except UndefinedParameterError as error:
                    if isinstance(error, UndefinedVarParameterError):
                        continue
                    line_num = self._find_json_path_line(
                        flow_data, ["Flow", flow_ref, "Parameter", param_key, "Value"]
                    )
                    flow_issues.append(
                        self._make_missing_parameter_issue(
                            flow_ref=flow_ref,
                            owner_type="Flow",
                            owner_name=flow_ref,
                            param_key=param_key,
                            error=error,
                            line_start=line_num,
                        )
                    )

            return flow_issues
        except Exception as e:
            LOGGER.error(f"Error checking flow parameters in flow '{flow_ref}': {e}")
            return flow_issues

    @staticmethod
    def _is_bound_by_container(
        container: Optional[object], param_key: str, container_name: str, context: str
    ) -> bool:
        """Returns whether a container binds a parameter of its subflow to a value, so that the
        subflow value is not used, as at runtime (see ParamParser.container_binding).
        """
        from dal.helpers.parsers import ParamParser

        if container is None:
            return False
        try:
            binding = ParamParser.container_binding(container, param_key, container_name, context)
            return binding is not None
        except UndefinedParameterError:
            # The binding is checked with the containers of the context flow
            return True

    def _make_missing_parameter_issue(
        self,
        flow_ref: str,
        owner_type: str,
        owner_name: str,
        param_key: str,
        error: UndefinedParameterError,
        line_start: Optional[int],
        json_path: Optional[str] = None,
        document_type: str = "Flow",
        document_name: Optional[str] = None,
    ) -> ProjIssue:
        """Convert a parser undefined-parameter error into a project issue."""

        reference_type = {
            UndefinedFlowParameterError: "flow",
            UndefinedConfigParameterError: "config",
            UndefinedVarParameterError: "var",
            UndefinedParamParameterError: "param",
        }.get(type(error), "parameter")

        details = (
            f" : \nResolution path:\n{str(error)}"
            if error.resolution_path and len(error.resolution_path) > 2
            else ""
        )

        if isinstance(error, InvalidParameterReferenceError):
            msg = (
                f"{owner_type} '{owner_name}' parameter '{param_key}' has an "
                f"invalid reference in Flow '{flow_ref}': {error.message}{details}"
            )
        else:
            reason = (
                f": {error.message}" if isinstance(error, UndefinedConfigParameterError) else ""
            )
            msg = (
                f"{owner_type} '{owner_name}' parameter '{param_key}' has an "
                f"undefined {reference_type} reference in Flow '{flow_ref}'{reason}{details}"
            )

        return MissingReferencedParameter(
            json_path=json_path or f"{flow_ref}.json",
            msg=msg,
            line_start=line_start,
            document_type=document_type,
            document_name=document_name or flow_ref,
        )

    def check_flow(
        self,
        flow_ref: str,
        context: Optional[str] = None,
        node_prefix: str = "",
        validate_parameters: bool = True,
        checked_flows: Optional[Set[str]] = None,
    ) -> List[ProjIssue]:
        """
        Check a specific flow for issues.

        Args:
            flow_ref: Reference of the flow to check.
            context: Flow context used for runtime-style parameter resolution.
            node_prefix: Container path from the context flow to this flow.
            validate_parameters: Whether to check the flow parameters in this context.
            checked_flows: Flows already checked in another context, whose references and
                links are not checked again. The flow is added to it.
        """

        flow_issues = []

        if checked_flows is None:
            checked_flows = set()

        if flow_ref not in checked_flows:
            checked_flows.add(flow_ref)
            flow_issues.extend(self._check_nodes_flows_ref_in_flow(flow_ref))
            flow_issues.extend(self._check_flow_links(flow_ref))

        if validate_parameters:
            flow_issues.extend(self._check_flow_parameters(flow_ref, context, node_prefix))

        try:
            flow_data = self._get_flow_dict(flow_ref)
            flow_content = flow_data.get("Flow", {}).get(flow_ref, {})
            self._downgrade_unreachable_issues(flow_ref, flow_data, flow_content, flow_issues)
        except Exception as e:
            LOGGER.debug(f"Error downgrading unreachable issues in flow {flow_ref}: {e}")

        return flow_issues

    def _check_nodes_flows_ref_in_flow(self, flow_ref: str) -> List[ProjIssue]:
        """
        Check that all nodes and flows referenced in a specific flow exist in the project.
        """
        flow_issues = []

        try:
            # Load the flow object
            flow_data = self._get_flow_dict(flow_ref)

            # Navigate to the actual flow data
            if "Flow" not in flow_data or flow_ref not in flow_data["Flow"]:
                return flow_issues  # Flow not found, no issues to report

            flow_content = flow_data["Flow"][flow_ref]

            # Check Container (subflows)
            if "Container" in flow_content:
                for container_name, container_data in flow_content["Container"].items():
                    template_name = container_data.get("ContainerFlow")
                    if template_name is not None and not self.object_exists("Flow", template_name):
                        line_num = self._find_json_path_line(
                            flow_data,
                            ["Flow", flow_ref, "Container", container_name, "ContainerFlow"],
                        )
                        issue = MissingMob(
                            json_path=f"{flow_ref}.json",
                            msg=f"Flow '{template_name}' missing, required by Flow '{flow_ref}' (instance '{container_name}')",
                            line_start=line_num,
                            document_type="Flow",
                            document_name=flow_ref,
                        )
                        flow_issues.append(issue)

            # Check NodeInst (node instances)
            if "NodeInst" in flow_content:
                for node_inst_name, node_inst_data in flow_content["NodeInst"].items():
                    template_name = node_inst_data.get("Template")
                    if template_name is not None and not self.object_exists("Node", template_name):
                        line_num = self._find_json_path_line(
                            flow_data,
                            ["Flow", flow_ref, "NodeInst", node_inst_name, "Template"],
                        )
                        issue = MissingMob(
                            json_path=f"{flow_ref}.json",
                            msg=f"Node '{template_name}' missing, required by Flow '{flow_ref}' (instance '{node_inst_name}')",
                            line_start=line_num,
                            document_type="Flow",
                            document_name=flow_ref,
                        )
                        flow_issues.append(issue)

        except Exception as e:
            LOGGER.error(f"Error checking flow {flow_ref}: {e}")
        return flow_issues

    def _check_flow_links(self, flow_ref: str) -> List[ProjIssue]:
        """
        Check that all links in a specific flow have valid instances and compatible ports.
        """
        flow_issues = []

        try:
            flow_data = self._get_flow_dict(flow_ref)

            if "Flow" not in flow_data or flow_ref not in flow_data["Flow"]:
                return flow_issues  # Flow not found, no issues to report

            flow_content = flow_data["Flow"][flow_ref]
            link_validator = self._get_link_validator()

            # Check all links
            if "Links" in flow_content:
                for link_id, link_data in flow_content["Links"].items():
                    from_path = link_data.get("From", "")
                    to_path = link_data.get("To", "")

                    # Validate link endpoints
                    flow_issues.extend(
                        link_validator.validate_link(
                            flow_ref, flow_data, flow_content, link_id, from_path, to_path
                        )
                    )

        except Exception as e:
            LOGGER.error(f"Error checking links in flow {flow_ref}: {e}")
        return flow_issues

    def object_exists(self, scope: str, ref: str) -> bool:
        """Check if an object exists in the workspace cache."""
        return ref in self._objects_by_scope.get(scope, set())

    def _find_json_path_line(self, json_data: dict, path: List[str]) -> Optional[int]:
        """Find a JSON path line using one cached line index per loaded document."""

        cache_key = id(json_data)
        if cache_key not in self._json_path_line_cache:
            self._json_path_line_cache[cache_key] = _build_json_path_line_index(json_data)

        line_num = self._json_path_line_cache[cache_key].get(tuple(path))
        if line_num is None:
            LOGGER.debug("Could not find path %s in JSON line index.", path)

        return line_num

    def _find_template_param_line(self, template: str, param_key: str) -> Optional[int]:
        """Find a Node template parameter line, loading the template only when an issue needs it."""

        try:
            node_data = self._get_node_dict(template)
        except Exception as e:
            LOGGER.debug(f"Error loading node {template} to locate parameter {param_key}: {e}")
            return None

        return self._find_json_path_line(
            node_data, ["Node", template, "Parameter", param_key, "Value"]
        )


class LinkValidator:
    """Link validator class."""

    def __init__(
        self,
        objects_by_scope: Dict,
        get_flow_dict: Callable[[str], dict],
        get_node_dict: Callable[[str], dict],
        line_lookup: Callable[[dict, List[str]], Optional[int]],
        logger,
    ):
        self._objects_by_scope = objects_by_scope
        self.logger = logger
        self._line_lookup = line_lookup
        # Documents are read and cached by the project validator
        self._get_flow_dict = get_flow_dict
        self._get_node_dict = get_node_dict
        self._flow_content_cache: Dict[str, dict] = {}
        # Map of (node_template, port_name) to port type dict.
        self._port_type_cache: Dict[Tuple[str, str], dict] = {}

    def _get_flow_content(self, flow_template: str) -> dict:
        """Get the content of a flow template."""
        if flow_template and not self._object_exists("Flow", flow_template):
            raise MissingFlowTemplateExc(flow_template)

        if flow_template not in self._flow_content_cache:
            template_flow_data = self._get_flow_dict(flow_template)
            if "Flow" not in template_flow_data or flow_template not in template_flow_data["Flow"]:
                raise MissingFlowTemplateExc(flow_template)
            self._flow_content_cache[flow_template] = template_flow_data["Flow"][flow_template]

        return self._flow_content_cache[flow_template]

    def validate_link(
        self,
        flow_ref: str,
        flow_data: dict,
        flow_content: dict,
        link_id: str,
        from_path: str,
        to_path: str,
    ) -> List[ProjIssue]:
        """
        Validate a single link.

        Args:
            flow_ref: Name of the flow containing the link
            flow_data: Full flow data dictionary (for line number lookup)
            flow_content: Flow content dictionary
            link_id: Link identifier
            from_path: Link source path (format: "node__subnode/port/out")
            to_path: Link destination path (format: "node__subnode/port/in")
        """
        issues = []

        # Parse link paths
        from_info = self._parse_link_path(
            flow_ref, flow_data, flow_content, from_path, "from", link_id
        )
        to_info = self._parse_link_path(flow_ref, flow_data, flow_content, to_path, "to", link_id)

        # Check if parsing succeeded
        if from_info.get("error"):
            issues.append(from_info["error"])
            return issues
        if to_info.get("error"):
            issues.append(to_info["error"])
            return issues

        # Keep mobtest parity: if a node/flow template is missing in a link path,
        # skip link checks here because template-reference validation already reports it.
        if from_info.get("template_missing") or to_info.get("template_missing"):
            return []

        # Check if ports exist on the node templates
        src_port_type = from_info.get("port_type")
        dst_port_type = to_info.get("port_type")

        # Check source port existence (mobtest parity: return early like 'continue')
        if not src_port_type:
            line_num = self._line_lookup(flow_data, ["Flow", flow_ref, "Links", link_id, "From"])
            issue = MissingNodePort(
                json_path=f"{flow_ref}.json",
                msg=f"Source port of link {link_id} does not exist | From: {from_path} | To: {to_path}",
                line_start=line_num,
                document_type="Flow",
                document_name=flow_ref,
            )
            issues.append(issue)
            return issues

        # Check destination port existence (mobtest parity: return early like 'continue')
        if not dst_port_type:
            line_num = self._line_lookup(flow_data, ["Flow", flow_ref, "Links", link_id, "To"])
            issue = MissingNodePort(
                json_path=f"{flow_ref}.json",
                msg=f"Destination port of link {link_id} does not exist | From: {from_path} | To: {to_path}",
                line_start=line_num,
                document_type="Flow",
                document_name=flow_ref,
            )
            issues.append(issue)
            return issues

        # Check port compatibility
        if not self._ports_match(src_port_type, dst_port_type):
            line_num = self._line_lookup(flow_data, ["Flow", flow_ref, "Links", link_id])
            issue = NonMatchingLinkPorts(
                json_path=f"{flow_ref}.json",
                msg=f"The ports of link {link_id} in Flow {flow_ref} do not match | From: {from_path} | To: {to_path}",
                line_start=line_num,
                document_type="Flow",
                document_name=flow_ref,
            )
            issues.append(issue)

        return issues

    def _parse_link_path(
        self,
        flow_ref: str,
        flow_data: dict,
        flow_content: dict,
        path: str,
        direction: str,
        link_id: str = None,
    ) -> dict:
        """
        Parse and validate a link path.

        Args:
            flow_ref: Flow name
            flow_data: Full flow data (for line number lookup)
            flow_content: Flow content dictionary
            path: Link path (e.g., "node_inst/port_name/in")
            direction: "from" or "to"
            link_id: Link identifier (for line number reporting)

        Returns:
            dict with parsing results and potential error
        """
        if path == "start/start/start":
            # Special start node, always valid - returns TransitionFor port type
            return {
                "valid": True,
                "instance": "start",
                "port": "start",
                "port_type": {
                    "Message": "Transition",
                    "Out": {"out": {"Message": "movai_msgs/Transition"}},
                    "Package": "movai_msgs",
                    "Template": "MovAI/TransitionFor",
                },
                "template": "start",
            }

        try:
            # Split path: node__subnode/port/direction
            parts = path.split("/")
            if len(parts) < 3:
                return {"valid": False}

            instances = parts[0].split("__")  # Can be nested: subflow__node
            port_name = "/".join(parts[1:-1])  # Port name can contain /
            port_direction = parts[-1]

            # Start with current flow
            current_flow_data = flow_content

            # Navigate through subflows (all but last instance)
            for i, instance in enumerate(instances[:-1]):
                # This should be a Container (subflow)
                if "Container" not in current_flow_data:
                    # Find line number for the link
                    line_num = (
                        self._line_lookup(
                            flow_data, ["Flow", flow_ref, "Links", link_id, direction.capitalize()]
                        )
                        if link_id
                        else None
                    )

                    issue = MissingFlowInstance(
                        json_path=f"{flow_ref}.json",
                        msg=f"Link {link_id} path references missing flow instance '{instance}' in Flow '{flow_ref}'",
                        line_start=line_num,
                        document_type="Flow",
                        document_name=flow_ref,
                    )
                    return {"valid": False, "error": issue}

                if instance not in current_flow_data["Container"]:
                    line_num = (
                        self._line_lookup(
                            flow_data, ["Flow", flow_ref, "Links", link_id, direction.capitalize()]
                        )
                        if link_id
                        else None
                    )
                    issue = MissingFlowInstance(
                        json_path=f"{flow_ref}.json",
                        msg=f"Flow instance '{instance}' not found in Flow '{flow_ref}' (referenced in link {link_id} path)",
                        line_start=line_num,
                        document_type="Flow",
                        document_name=flow_ref,
                    )
                    return {"valid": False, "error": issue}

                # Get flow template and move to that flow data (mobtest parity)
                template_name = current_flow_data["Container"][instance].get("ContainerFlow")
                if not template_name:
                    raise MissingFlowTemplateExc(template_name)

                current_flow_data = self._get_flow_content(template_name)

            # Last instance should be a NodeInst
            final_instance = instances[-1]
            if "NodeInst" not in current_flow_data:
                line_num = (
                    self._line_lookup(
                        flow_data, ["Flow", flow_ref, "Links", link_id, direction.capitalize()]
                    )
                    if link_id
                    else None
                )
                issue = MissingNodeInstance(
                    json_path=f"{flow_ref}.json",
                    msg=f"Link {link_id} path references missing node instance '{final_instance}' in Flow '{flow_ref}'",
                    line_start=line_num,
                    document_type="Flow",
                    document_name=flow_ref,
                )
                return {"valid": False, "error": issue}

            if final_instance not in current_flow_data["NodeInst"]:
                line_num = (
                    self._line_lookup(
                        flow_data, ["Flow", flow_ref, "Links", link_id, direction.capitalize()]
                    )
                    if link_id
                    else None
                )
                issue = MissingNodeInstance(
                    json_path=f"{flow_ref}.json",
                    msg=f"Node instance '{final_instance}' not found in Flow '{flow_ref}' (referenced in link {link_id} path)",
                    line_start=line_num,
                    document_type="Flow",
                    document_name=flow_ref,
                )
                return {"valid": False, "error": issue}

            # Get the node template name and load port information
            node_inst_data = current_flow_data["NodeInst"][final_instance]
            template_name = node_inst_data.get("Template")

            # Get port type from the node template
            port_type = self._get_port_type(template_name, port_name) if template_name else {}

            return {
                "valid": True,
                "instance": final_instance,
                "port": port_name,
                "port_type": port_type,
                "template": template_name,
            }

        except (MissingNodeTemplateExc, MissingFlowTemplateExc):
            return {"valid": False, "template_missing": True}
        except Exception as e:
            self.logger.warning(f"Error parsing link path {path}: {e}")
            return {"valid": False}

    def _get_port_type(self, node_template: str, port_name: str) -> dict:
        """
        Get port type information from a Node template.
        Equivalent to mobtest: template_node.dict_data["Node"][template_name]["PortsInst"][port_name]

        Args:
            node_template: Name of the Node template
            port_name: Name of the port

        Returns:
            Port type dictionary or empty dict if port not found
        """
        if not node_template or (node_template and not self._object_exists("Node", node_template)):
            raise MissingNodeTemplateExc(node_template)

        cache_key = (node_template, port_name)
        if cache_key in self._port_type_cache:
            return self._port_type_cache[cache_key]

        try:
            node_data = self._get_node_dict(node_template)

            # Direct access equivalent to mobtest's template_node.dict_data["Node"][template_name]["PortsInst"]
            if "Node" in node_data and node_template in node_data["Node"]:
                node_content = node_data["Node"][node_template]
                ports_inst = node_content.get("PortsInst", {})
                port_type = ports_inst.get(port_name, {})
                self._port_type_cache[cache_key] = port_type
                return port_type

            self._port_type_cache[cache_key] = {}
            return {}
        except MissingNodeTemplateExc:
            raise
        except Exception as e:
            self.logger.debug(f"Error getting port type for {node_template}/{port_name}: {e}")
            self._port_type_cache[cache_key] = {}
            return {}

    def _ports_match(self, src_port: dict, dst_port: dict) -> bool:
        """
        Check if source and destination ports are compatible.
        Based on mobtest Link.ports_match() logic.

        Args:
            src_port: Source port type dictionary
            dst_port: Destination port type dictionary

        Returns:
            True if ports are compatible, False otherwise
        """
        try:
            # Get port attributes safely
            src_pkg = src_port.get("Package", "")
            src_msg = src_port.get("Message", "")
            src_template = src_port.get("Template", "")
            src_out = src_port.get("Out", {}).get("out", {}).get("Message", "")

            dst_pkg = dst_port.get("Package", "")
            dst_msg = dst_port.get("Message", "")
            dst_template = dst_port.get("Template", "")
            dst_in = dst_port.get("In", {}).get("in", {}).get("Message", "")

            # Source: movai_msgs/Any (can connect to anything except transitions)
            if (
                src_pkg == "movai_msgs"
                and src_msg == "Any"
                and src_template == "ROS1/Publisher"
                and src_out == "movai_msgs/Any"
                and not (
                    dst_pkg == "movai_msgs"
                    and dst_msg == "Transition"
                    and dst_template == "MovAI/TransitionTo"
                    and dst_in == "movai_msgs/Transition"
                )
            ):
                return True

            # Destination: movai_msgs/Any (can receive from anything except transitions)
            if (
                dst_pkg == "movai_msgs"
                and dst_msg == "Any"
                and dst_template == "ROS1/Subscriber"
                and dst_in == "movai_msgs/Any"
                and not (
                    src_pkg == "movai_msgs"
                    and src_msg == "Transition"
                    and src_template == "MovAI/TransitionFor"
                    and src_out == "movai_msgs/Transition"
                )
            ):
                return True

            # MovAI internal packages
            if src_pkg == dst_pkg == "movai_msgs":
                # Dependency
                if (
                    src_msg == dst_msg == "Dependency"
                    and src_template == "MovAI/Depends"
                    and dst_template == "MovAI/Dependency"
                    and src_out == dst_in == "movai_msgs/Dependency"
                ):
                    return True

                # Transition
                if (
                    src_msg == dst_msg == "Transition"
                    and src_template == "MovAI/TransitionFor"
                    and dst_template == "MovAI/TransitionTo"
                    and src_out == dst_in == "movai_msgs/Transition"
                ):
                    return True

                # ROS1 Nodelet
                if (
                    src_msg == dst_msg == "Nodelet"
                    and src_template == "ROS1/NodeletClient"
                    and dst_template == "ROS1/NodeletServer"
                    and src_out == dst_in == "movai_msgs/Nodelet"
                ):
                    return True

                # ROS1 Plugin
                if (
                    src_msg == dst_msg == "Plugin"
                    and src_template == "ROS1/PluginClient"
                    and dst_template == "ROS1/PluginServer"
                    and src_out == dst_in == "movai_msgs/Plugin"
                ):
                    return True

                # ROS1 Reconfigure
                if (
                    src_msg == dst_msg == "Reconfigure"
                    and src_template == "ROS1/ReconfigureClient"
                    and dst_template == "ROS1/ReconfigureServer"
                    and src_out == dst_in == "movai_msgs/Reconfigure"
                ):
                    return True

            # Package match
            if src_pkg == dst_pkg:
                # Message match
                if src_msg == dst_msg:
                    # Topic pair: publisher/subscriber, regardless of ROS1 or ROS2 implementation
                    if src_template in {"ROS1/Publisher", "ROS2/Publisher"} and dst_template in {
                        "ROS1/Subscriber",
                        "ROS2/Subscriber",
                    }:
                        return True

                    # ROS1 service
                    if (
                        src_template == "ROS1/ServiceClient"
                        and dst_template == "ROS1/ServiceServer"
                        and src_out == dst_in
                    ):
                        return True

                    # ROS1 action (bidirectional)
                    if (
                        src_template == "ROS1/ActionClient" and dst_template == "ROS1/ActionServer"
                    ) or (
                        src_template == "ROS1/ActionServer" and dst_template == "ROS1/ActionClient"
                    ):
                        return True

            # ROS1 pub/topichz
            if (
                src_template == "ROS1/Publisher"
                and dst_template == "ROS1/TopicHz"
                and dst_msg == "Any"
                and dst_pkg == "movai_msgs"
            ):
                return True

            return False

        except Exception as e:
            self.logger.debug(f"Error checking port compatibility: {e}")
            return True

    def _object_exists(self, scope: str, ref: str) -> bool:
        """Check if an object exists in the workspace cache."""
        return ref in self._objects_by_scope.get(scope, set())


def _build_json_path_line_index(json_data: dict) -> Dict[Tuple[str, ...], int]:
    """Build a line-number index for all object keys in one formatted JSON document."""

    try:
        json_str = json.dumps(json_data, indent=4, sort_keys=True)
        lines = json_str.split("\n")
        line_index: Dict[Tuple[str, ...], int] = {}
        key_pattern = re.compile(r'^(\s*)"((?:\\.|[^"\\])+)":\s*')
        path_stack: List[str] = []

        for line_num, line in enumerate(lines, start=1):
            match = key_pattern.match(line)
            if not match:
                continue

            indent, raw_key = match.groups()
            parent_count = max((len(indent) // 4) - 1, 0)
            key = json.loads(f'"{raw_key}"')
            path_stack = path_stack[:parent_count] + [key]
            line_index[tuple(path_stack)] = line_num

        return line_index
    except Exception as e:
        LOGGER.debug(f"Error building JSON path line index: {e}")
        return {}
