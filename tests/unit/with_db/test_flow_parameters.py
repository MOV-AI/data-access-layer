import pytest

TEST_NODE = "FlowParamTestNode"
FLOW_WITH_PARAM = "test_flow_parameter_with_param"
FLOW_MISSING_PARAM = "test_flow_parameter_missing_param"
PARENT_FLOW = "test_flow_parameter_parent"
PARENT_FLOW_WITH_CONTAINER_PARAM = "test_flow_parameter_parent_with_container_param"
NESTED_PARENT_FLOW = "test_flow_parameter_nested_parent"
NESTED_MISSING_PARENT_FLOW = "test_flow_parameter_nested_missing_parent"
NESTED_MISSING_CHILD_FLOW = "test_flow_parameter_nested_missing_child"
NESTED_PARENT_FLOW_WITH_ANCESTOR_CONTAINER_PARAM = (
    "test_flow_parameter_nested_parent_with_ancestor_container_param"
)
NESTED_CHILD_FLOW = "test_flow_parameter_nested_child"
NESTED_GRANDCHILD_FLOW = "test_flow_parameter_nested_grandchild"
CHILD_FLOW = "test_flow_parameter_child"
FLOW_REF_IN_FLOW_PARAM = "test_flow_parameter_flow_ref_in_flow_param"
FLOW_REF_IN_FLOW_PARAM_PARENT = f"{FLOW_REF_IN_FLOW_PARAM}_parent"
FLOW_REF_IN_FLOW_PARAM_PARENT_WITH_CONTAINER_PARAM = (
    f"{FLOW_REF_IN_FLOW_PARAM}_parent_with_container_param"
)
INVALID_REFERENCES_FLOW = "test_flow_parameter_invalid_references"
CONTAINER_BINDING_CHILD_FLOW = "test_flow_parameter_container_binding_child"
CONTAINER_BINDING_PARENT_FLOW = "test_flow_parameter_container_binding_parent"
NODE_INST = "test_node"
CONTAINER = "child"
FLOW_PARAMETER_FLOWS = [
    FLOW_WITH_PARAM,
    FLOW_MISSING_PARAM,
    CHILD_FLOW,
    PARENT_FLOW,
    PARENT_FLOW_WITH_CONTAINER_PARAM,
    NESTED_PARENT_FLOW,
    NESTED_MISSING_PARENT_FLOW,
    NESTED_MISSING_CHILD_FLOW,
    NESTED_PARENT_FLOW_WITH_ANCESTOR_CONTAINER_PARAM,
    NESTED_CHILD_FLOW,
    NESTED_GRANDCHILD_FLOW,
    FLOW_REF_IN_FLOW_PARAM,
    FLOW_REF_IN_FLOW_PARAM_PARENT,
    FLOW_REF_IN_FLOW_PARAM_PARENT_WITH_CONTAINER_PARAM,
    INVALID_REFERENCES_FLOW,
    CONTAINER_BINDING_CHILD_FLOW,
    CONTAINER_BINDING_PARENT_FLOW,
]
FLOW_PARAMETER_NODES = [TEST_NODE]
FLOW_PARAMETER_CONFIGURATIONS = [
    "test_flow_parameter_config",
]


@pytest.fixture()
def flow_parameter_test_data(global_db, metadata_folder_flow_parameters):
    """Import the minimal node/flow graph needed by the flow parameter tests."""

    from dal.scopes.configuration import Configuration
    from dal.scopes.flow import Flow
    from dal.scopes.node import Node
    from dal.scopes.package import Package
    from dal.tools.backup import Importer

    Package.clear_packagedata()

    importer = Importer(
        metadata_folder_flow_parameters,
        force=True,
        dry=False,
        debug=False,
        recursive=True,
        clean_old_data=True,
    )
    importer.run({"Configuration": FLOW_PARAMETER_CONFIGURATIONS})
    importer.run({"Node": FLOW_PARAMETER_NODES})
    importer.run({"Flow": FLOW_PARAMETER_FLOWS})

    yield

    for flow_name in FLOW_PARAMETER_FLOWS:
        try:
            Flow(flow_name).remove(force=True)
        except Exception:
            print(f"Failed to remove flow {flow_name} during cleanup.")

    for node_name in FLOW_PARAMETER_NODES:
        try:
            Node(node_name).remove(force=True)
        except Exception:
            print(f"Failed to remove node {node_name} during cleanup.")

    for config_name in FLOW_PARAMETER_CONFIGURATIONS:
        try:
            Configuration(config_name).remove(force=True)
        except Exception:
            print(f"Failed to remove configuration {config_name} during cleanup.")

    Package.clear_packagedata()


class TestFlowParameters:
    def test_flow_parameter_exists(self, flow_parameter_test_data):
        """
        Test that a parameter defined in the flow is parsed correctly.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_WITH_PARAM).get_node_params(NODE_INST)

        assert params["log_description"] == "Parameter is parsed correctly"

    def test_missing_flow_parameter_raises_error(self, flow_parameter_test_data):
        """
        Test that a missing parameter in the current flow raises an error.
        """
        from dal.exceptions import UndefinedFlowParameterError
        from dal.models.flow import Flow

        with pytest.raises(
            UndefinedFlowParameterError,
            match=f'Flow parameter "param" is not defined in flow "{FLOW_MISSING_PARAM}"',
        ):
            Flow(FLOW_MISSING_PARAM).get_node_params(NODE_INST)

    def test_missing_flow_parameter_returns_unresolved_when_errors_disabled(
        self, flow_parameter_test_data, monkeypatch
    ):
        """
        Test that disabled validation preserves the old unresolved flow parameter value.
        """
        from dal.helpers import parsers
        from dal.models.flow import Flow

        monkeypatch.setattr(parsers, "RAISE_FLOW_VALIDATION_ERRORS", False)

        params = Flow(FLOW_MISSING_PARAM).get_node_params(NODE_INST)

        assert params["log_description"] == "Parameter is $(flow param)"

    def test_flow_parameter_can_be_resolved_from_direct_parent_flow(self, flow_parameter_test_data):
        """
        Test that a subflow can resolve a missing parameter from its direct parent flow.
        """
        from dal.models.flow import Flow

        params = Flow(PARENT_FLOW).get_node_params(f"{CONTAINER}__{NODE_INST}")

        assert params["log_description"] == "Parameter is parent value"

    def test_flow_parameter_does_not_skip_missing_direct_parent_flow(
        self, flow_parameter_test_data
    ):
        """
        Test that a subflow does not skip a missing parent parameter to use a grandparent value.
        """
        from dal.exceptions import UndefinedFlowParameterError
        from dal.models.flow import Flow

        with pytest.raises(
            UndefinedFlowParameterError,
            match=f'Flow parameter "param" is not defined in flow "{NESTED_MISSING_CHILD_FLOW}"',
        ):
            Flow(NESTED_MISSING_PARENT_FLOW).get_node_params("child__grandchild__test_node")

    def test_missing_direct_parent_flow_uses_old_inheritance_when_errors_disabled(
        self, flow_parameter_test_data, monkeypatch
    ):
        """
        Test that disabled validation preserves the old grandparent fallback behavior.
        """
        from dal.helpers import parsers
        from dal.models.flow import Flow

        monkeypatch.setattr(parsers, "RAISE_FLOW_VALIDATION_ERRORS", False)

        params = Flow(NESTED_MISSING_PARENT_FLOW).get_node_params("child__grandchild__test_node")

        assert params["log_description"] == "Parameter is grandparent value"

    def test_flow_parameter_can_be_bound_by_parent_container(self, flow_parameter_test_data):
        """
        Test that a subflow parameter can be bound by the parent container.
        """
        from dal.models.flow import Flow

        params = Flow(PARENT_FLOW_WITH_CONTAINER_PARAM).get_node_params(f"{CONTAINER}__{NODE_INST}")

        assert params["log_description"] == "Parameter is parent value"

    def test_flow_parameter_can_be_resolved_through_explicit_pass_through_chain(
        self, flow_parameter_test_data
    ):
        """
        Test that nested subflows can explicitly pass a flow parameter up one level at a time.
        """
        from dal.models.flow import Flow

        params = Flow(NESTED_PARENT_FLOW).get_node_params("child__grandchild__test_node")

        assert params["log_description"] == "Parameter is nested parent value"

    def test_flow_validator_uses_parent_context_for_recursive_subflows(
        self, flow_parameter_test_data
    ):
        """
        Test that recursive flow validation parses subflow parameters in the parent context.
        """
        from dal.validation.flow_validator import FlowValidator

        validator_output = FlowValidator(NESTED_PARENT_FLOW).validate_flow()

        assert validator_output.summary.total_issues == 0

    def test_flow_parameter_can_be_bound_by_ancestor_container_through_pass_through_chain(
        self, flow_parameter_test_data
    ):
        """
        Test nested subflows can pass a parameter through to an ancestor container binding.
        """
        from dal.models.flow import Flow

        params = Flow(NESTED_PARENT_FLOW_WITH_ANCESTOR_CONTAINER_PARAM).get_node_params(
            "child__grandchild__test_node"
        )

        assert params["log_description"] == "Parameter is ancestor container value"

    def test_flow_parameter_can_reference_another_flow_parameter(self, flow_parameter_test_data):
        """
        Test that a flow parameter can reference another parameter of the same flow with
        $(flow p), as documented, when the flow is run directly.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params("flow_ref_node")

        assert params["log_description"] == "Parameter is derived from base value"

    def test_flow_and_param_references_in_flow_parameters_are_equivalent(
        self, flow_parameter_test_data
    ):
        """
        Test that $(flow p) and $(param p) resolve the same way in a directly run flow.
        """
        from dal.models.flow import Flow

        flow = Flow(FLOW_REF_IN_FLOW_PARAM)

        assert (
            flow.get_node_params("flow_ref_node")["log_description"]
            == flow.get_node_params("param_ref_node")["log_description"]
        )

    def test_flow_parameter_can_nest_a_flow_reference_in_a_config_reference(
        self, flow_parameter_test_data
    ):
        """
        Test a flow parameter $(config $(flow p).key), as used by manager_mqtt's
        smart_config_file_name, when the flow is run directly.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params("config_node")

        assert params["log_description"] == "Parameter is smart config value"

    @pytest.mark.parametrize(
        "node_inst, expected",
        [
            ("flow_ref_node", "Parameter is derived from base value"),
            ("config_node", "Parameter is smart config value"),
        ],
    )
    def test_flow_reference_in_flow_parameter_uses_subflow_defaults(
        self, flow_parameter_test_data, node_inst, expected
    ):
        """
        Test that a subflow whose flow parameters use $(flow p) keeps its own values when the
        parent does not provide them.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_REF_IN_FLOW_PARAM_PARENT).get_node_params(f"{CONTAINER}__{node_inst}")

        assert params["log_description"] == expected

    def test_flow_reference_in_flow_parameter_can_be_overridden_by_parent_container(
        self, flow_parameter_test_data
    ):
        """
        Test that a value passed by the parent container overrides the subflow's own value of a
        parameter referenced with $(flow p) in another flow parameter.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_REF_IN_FLOW_PARAM_PARENT_WITH_CONTAINER_PARAM).get_node_params(
            f"{CONTAINER}__flow_ref_node"
        )

        assert params["log_description"] == "Parameter is derived from container value"

    @pytest.mark.parametrize(
        "node_inst, param", [("self_ref_node", "self_ref"), ("cycle_node", "cycle_a")]
    )
    def test_flow_parameter_reference_cycle_raises_error(
        self, flow_parameter_test_data, node_inst, param
    ):
        """
        Test that a flow parameter referencing itself, directly or through another flow
        parameter, raises an error in a directly run flow instead of recursing.
        """
        from dal.exceptions import UndefinedFlowParameterError
        from dal.models.flow import Flow

        with pytest.raises(UndefinedFlowParameterError, match="references itself"):
            Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params(node_inst)

    def test_flow_parameter_reference_cycle_returns_unresolved_when_errors_disabled(
        self, flow_parameter_test_data, monkeypatch
    ):
        """
        Test that disabled validation returns a self-referencing flow parameter unresolved.
        """
        from dal.helpers import parsers
        from dal.models.flow import Flow

        monkeypatch.setattr(parsers, "RAISE_FLOW_VALIDATION_ERRORS", False)

        params = Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params("self_ref_node")

        assert params["log_description"] == "Parameter is $(flow self_ref)"

    @pytest.mark.parametrize(
        "node_inst, expected",
        [
            ("falsy_param_node", "Parameter is False"),
            ("falsy_flow_node", "Parameter is False"),
            ("zero_flow_node", "Parameter is 0"),
        ],
    )
    def test_falsy_flow_parameter_values_are_resolved(
        self, flow_parameter_test_data, node_inst, expected
    ):
        """
        Test that a flow parameter referenced with $(param p) or $(flow p) resolves to its value
        when that value is falsy (False, 0), instead of staying unresolved.
        """
        from dal.models.flow import Flow

        params = Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params(node_inst)

        assert params["log_description"] == expected

    def test_self_referencing_param_reference_raises_error(self, flow_parameter_test_data):
        """
        Test that a flow parameter referencing itself with $(param p) raises an error instead
        of recursing.
        """
        from dal.exceptions import UndefinedParamParameterError
        from dal.models.flow import Flow

        with pytest.raises(UndefinedParamParameterError, match="references itself"):
            Flow(FLOW_REF_IN_FLOW_PARAM).get_node_params("param_self_ref_node")


def _get_log_description(flow_ref: str, node_inst: str, timeout: float = 10) -> object:
    """Returns the parsed log_description of a node instance, failing if parsing hangs."""

    import threading

    from dal.models.flow import Flow

    result = {}

    def parse():
        try:
            result["value"] = Flow(flow_ref).get_node_params(node_inst)["log_description"]
        except Exception as error:  # pylint: disable=broad-except
            result["error"] = error

    thread = threading.Thread(target=parse, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"Parsing {node_inst} did not finish in {timeout}s"
    if "error" in result:
        raise result["error"]
    return result["value"]


class TestInvalidParameterReferences:
    """Parameter references that used to fail with a generic exception, hang or resolve silently."""

    @pytest.mark.parametrize(
        "node_inst, expected",
        [
            ("number_node", "Parameter is 5"),
            ("list_node", ["a", "b"]),
            ("bool_node", "Parameter is True"),
        ],
    )
    def test_non_string_flow_parameter_values_are_resolved(
        self, flow_parameter_test_data, node_inst, expected
    ):
        """
        Test that a flow parameter whose value is stored as a number, a list or a bool resolves
        as its string form would, instead of raising TypeError.
        """

        assert _get_log_description(INVALID_REFERENCES_FLOW, node_inst) == expected

    def test_literal_with_unhashable_key_is_returned_as_string(self, flow_parameter_test_data):
        """
        Test that a value that looks like a Python literal but cannot be evaluated, such as a
        dict with a list key, is returned as a string instead of raising TypeError.
        """

        assert _get_log_description(INVALID_REFERENCES_FLOW, "unhashable_literal_node") == (
            "{[1]: 2}"
        )

    @pytest.mark.parametrize(
        "node_inst, match",
        [
            ("config_without_key_node", "expected \\$\\(config <configuration>.<key>\\)"),
            ("var_without_name_node", "expected \\$\\(var <scope>.<name>\\)"),
            ("var_invalid_scope_node", '"robto" is not a valid scope'),
        ],
    )
    def test_malformed_reference_raises_error(self, flow_parameter_test_data, node_inst, match):
        """
        Test that a malformed reference raises InvalidParameterReferenceError instead of being
        logged and left unresolved, or raising a generic exception.
        """
        from dal.exceptions import InvalidParameterReferenceError

        with pytest.raises(InvalidParameterReferenceError, match=match):
            _get_log_description(INVALID_REFERENCES_FLOW, node_inst)

    @pytest.mark.parametrize(
        "node_inst, message",
        [
            (
                "config_missing_parent_node",
                '"missing.child" is not defined in configuration "test_flow_parameter_config": '
                'the configuration has no key "missing"',
            ),
            (
                "config_missing_key_node",
                '"configurations.missing" is not defined in configuration '
                '"test_flow_parameter_config": "configurations" has no key "missing"',
            ),
            (
                "config_key_below_scalar_node",
                '"configurations.port.number" is not defined in configuration '
                '"test_flow_parameter_config": "configurations.port" is the value 1883, '
                "not a group of keys",
            ),
            (
                "config_key_below_empty_node",
                '"configurations.empty.child" is not defined in configuration '
                '"test_flow_parameter_config": "configurations.empty" is empty, '
                "not a group of keys",
            ),
        ],
    )
    def test_undefined_config_key_raises_error(self, flow_parameter_test_data, node_inst, message):
        """
        Test that: a config reference to:
        -  a missing key
        -  a key below a value that is not a group of keys

        raises UndefinedConfigParameterError, explaining which part of the configuration is wrong,
        instead of resolving to None or raising a generic exception.
        """
        from dal.exceptions import UndefinedConfigParameterError

        with pytest.raises(UndefinedConfigParameterError) as error:
            _get_log_description(INVALID_REFERENCES_FLOW, node_inst)

        assert error.value.message == message

    def test_undefined_config_key_uses_none_when_errors_disabled(
        self, flow_parameter_test_data, monkeypatch
    ):
        """
        Test that disabled validation keeps the old None value of an undefined config key.
        """
        from dal.helpers import parsers

        monkeypatch.setattr(parsers, "RAISE_FLOW_VALIDATION_ERRORS", False)

        assert _get_log_description(INVALID_REFERENCES_FLOW, "config_missing_key_node") == (
            "Parameter is None"
        )

    def test_config_key_with_null_value_resolves_to_none(self, flow_parameter_test_data):
        """
        Test that a config key that exists with an empty value is not reported as undefined.
        """

        assert _get_log_description(INVALID_REFERENCES_FLOW, "config_null_value_node") == (
            "Parameter is None"
        )

    def test_falsy_var_value_is_resolved(self, flow_parameter_test_data):
        """
        Test that a var set to a falsy value resolves to it instead of being reported as
        undefined.
        """
        from dal.models.var import Var

        var = Var("robot")
        var.flow_param_test_falsy = 0
        try:
            assert _get_log_description(INVALID_REFERENCES_FLOW, "var_falsy_node") == (
                "Parameter is 0"
            )
        finally:
            var.delete("flow_param_test_falsy")

    def test_falsy_param_values_are_resolved(self, flow_parameter_test_data):
        """
        Test that a node instance parameter referencing another one set to a falsy value
        (0, False) with $(param p) resolves to it instead of staying unresolved.
        """

        assert _get_log_description(INVALID_REFERENCES_FLOW, "param_falsy_node") == (
            "Parameter is 0 and False"
        )

    @pytest.mark.parametrize("node_inst", ["param_self_ref_node", "param_cycle_node"])
    def test_param_reference_cycle_raises_error(self, flow_parameter_test_data, node_inst):
        """
        Test that a node instance parameter referencing itself with $(param p), directly or
        through another parameter, raises an error instead of RecursionError.
        """
        from dal.exceptions import UndefinedParamParameterError

        with pytest.raises(UndefinedParamParameterError, match="references itself"):
            _get_log_description(INVALID_REFERENCES_FLOW, node_inst)

    @pytest.mark.parametrize(
        "node_inst", ["param_self_ref_node", "param_cycle_node", "param_doubling_node"]
    )
    def test_param_reference_cycle_returns_unresolved_when_errors_disabled(
        self, flow_parameter_test_data, monkeypatch, node_inst
    ):
        """
        Test that disabled validation leaves a $(param p) reference cycle unresolved, also when
        the unresolved references grow in number, as in p = "$(param p) $(param p)".
        """
        from dal.helpers import parsers

        monkeypatch.setattr(parsers, "RAISE_FLOW_VALIDATION_ERRORS", False)

        assert "$(param " in _get_log_description(INVALID_REFERENCES_FLOW, node_inst)

    def test_repeated_and_chained_param_references_are_not_cycles(self, flow_parameter_test_data):
        """
        Test that a parameter referenced twice, or through another parameter, is not reported as
        a reference cycle.
        """

        assert _get_log_description(INVALID_REFERENCES_FLOW, "param_chain_node") == (
            "Parameter is chained and chained"
        )

    def test_validator_reports_malformed_reference_as_invalid(self, flow_parameter_test_data):
        """
        Test that the flow validator reports a malformed reference as an invalid reference,
        with the reason, instead of an undefined one.
        """
        from dal.validation.flow_validator import FlowValidator

        messages = [
            issue.msg for issue in FlowValidator(INVALID_REFERENCES_FLOW).validate_flow().issues
        ]

        assert (
            "Node instance 'config_without_key_node' parameter 'log_description' has an invalid "
            f"reference in Flow '{INVALID_REFERENCES_FLOW}': Invalid configuration reference "
            '"$(config test_flow_parameter_config)", expected $(config <configuration>.<key>)'
        ) in messages


class TestContainerBindingsInSubflowParameters:
    """Subflow parameters whose values depend on the bindings of the parent container."""

    @pytest.mark.parametrize(
        "node_inst, expected",
        [
            # the container binds "overridden", whose subflow value references an undefined
            # parameter: that value is not evaluated
            ("overridden_node", "Parameter is explicit override"),
            # "uses_supplied" references "supplied", which only the container binds
            ("uses_supplied_node", "Parameter is from container supplied"),
            # "alias" reads "derived_base" with $(param ...), which references "base", bound by
            # the container
            ("alias_node", "Parameter is derived from container base"),
            # "uses_empty_bound" reads "empty_bound" with $(param ...): the container binding
            # overrides the empty subflow value
            ("uses_empty_bound_node", "Parameter is from container empty"),
            # as it overrides a subflow value that is not empty
            ("uses_set_bound_node", "Parameter is from container set"),
        ],
    )
    def test_subflow_parameter_uses_container_bindings(
        self, flow_parameter_test_data, node_inst, expected
    ):
        """
        Test that a subflow parameter resolves with the bindings of its parent container.
        """

        assert (
            _get_log_description(CONTAINER_BINDING_PARENT_FLOW, f"{CONTAINER}__{node_inst}")
            == expected
        )

    def test_validator_uses_container_bindings_for_subflow_parameters(
        self, flow_parameter_test_data
    ):
        """
        Test that the flow validator resolves subflow parameters with the bindings of their
        parent container, as at runtime, so that only the parameters that would fail at runtime
        are reported, including parameter names with "__", in the subflow and the parent.
        """
        from dal.validation.flow_validator import FlowValidator

        messages = [
            issue.msg
            for issue in FlowValidator(CONTAINER_BINDING_PARENT_FLOW).validate_flow().issues
        ]

        assert messages == [
            f"Flow '{CONTAINER_BINDING_CHILD_FLOW}' parameter 'broken' has an undefined flow "
            f"reference in Flow '{CONTAINER_BINDING_CHILD_FLOW}'",
            # bound to "None" by the container, which keeps the subflow value
            f"Flow '{CONTAINER_BINDING_CHILD_FLOW}' parameter 'none_bound' has an undefined config "
            f"reference in Flow '{CONTAINER_BINDING_CHILD_FLOW}': Configuration "
            "missing_configuration does not exist",
        ]
