import pytest

FLOW = "test_start_node_linked_by_flow_and_subflow"
SUBFLOW = "delete_me"
NODE = "delete_me"


@pytest.fixture()
def start_nodes_test_data(global_db, metadata_folder):
    """Import a flow and its subflow, which both link the same node to start."""

    from dal.scopes.flow import Flow
    from dal.scopes.node import Node
    from dal.scopes.package import Package
    from dal.tools.backup import Importer

    Package.clear_packagedata()

    importer = Importer(
        metadata_folder,
        force=True,
        dry=False,
        debug=False,
        recursive=True,
        clean_old_data=True,
    )
    importer.run({"Node": [NODE]})
    importer.run({"Flow": [SUBFLOW, FLOW]})

    yield

    for flow_name in [FLOW, SUBFLOW]:
        try:
            Flow(flow_name).remove(force=True)
        except Exception:
            print(f"Failed to remove flow {flow_name} during cleanup.")

    try:
        Node(NODE).remove(force=True)
    except Exception:
        print(f"Failed to remove node {NODE} during cleanup.")

    Package.clear_packagedata()


class TestFlowStartNodes:
    @pytest.mark.parametrize("flow_module", ["dal.models.flow", "dal.scopes.flow"])
    def test_start_node_linked_by_flow_and_subflow(self, start_nodes_test_data, flow_module):
        """A node linked to start by both a flow and its subflow is a start node once."""
        import importlib

        Flow = importlib.import_module(flow_module).Flow

        assert Flow(FLOW).get_start_nodes() == ["subflow__delete_me"]
