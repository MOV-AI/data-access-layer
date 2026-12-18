"""Tests for the Importer check_write and Exporter check_read hooks."""

import json

import pytest

PREFIX = "write_check_"


class Refused(Exception):
    """Raised by the test checks to refuse a document."""


def alert(label: str) -> dict:
    return {"Label": label, "Title": label, "Info": "", "Action": "", "User": ""}


def alert_file(*names: str, **other_scopes: dict) -> str:
    return json.dumps({"Alert": {name: alert(name) for name in names}, **other_scopes})


def alert_file_with_label(name: str, label: str) -> str:
    """A document whose key differs from its (schema-valid) Label."""
    return json.dumps({"Alert": {name: alert(label)}})


@pytest.fixture
def db(global_db):
    """The global DB, without the test documents before and after each test."""

    def clean():
        global_db.unsafe_delete({"Alert": {f"{PREFIX}*": "*"}})
        global_db.unsafe_delete({"Ports": {f"{PREFIX}*": "*"}})

    clean()
    yield global_db
    clean()


def exists(db, scope: str, name: str) -> bool:
    return db.exists_by_args(scope, Name=name)


def run_import(objects: dict, files: dict, check_write=None) -> dict:
    from dal.tools.backup import Importer
    from dal.utils.project_metadata import InMemoryProjectSource

    importer = Importer(
        None,
        source=InMemoryProjectSource(files),
        force=True,
        dry=False,
        debug=False,
        recursive=False,
        clean_old_data=True,
        check_write=check_write,
    )
    return importer.run(objects)


def failed_keys(report: dict):
    return [(entry["scope"], entry["name"], entry["error_type"]) for entry in report["failed"]]


class TestImporterWritesOnlyTheNamedDocument:
    def test_other_entries_of_the_file_are_not_written(self, db):
        """
        Test that in a file with multiple entries,
        only the document named in the import list is written to the database.
        """
        named, other_name = f"{PREFIX}named", f"{PREFIX}other"
        files = {
            f"Alert/{named}.json": alert_file(
                named, other_name, Ports={f"{PREFIX}port": {"Label": "x"}}
            )
        }

        report = run_import({"Alert": [named]}, files)

        assert report["imported"] == [{"scope": "Alert", "name": named}]
        assert exists(db, "Alert", named)
        assert not exists(db, "Alert", other_name)
        assert not exists(db, "Ports", f"{PREFIX}port")


class TestImporterCheckWrite:
    def test_refused_document_is_reported_and_not_written(self, db):
        """
        Test that a document refused by the check_write function
        is reported and not written to the database.
        """
        allowed, refused = f"{PREFIX}allowed", f"{PREFIX}refused"
        files = {
            f"Alert/{allowed}.json": alert_file(allowed),
            f"Alert/{refused}.json": alert_file(refused),
        }

        def check_write(scope, name):
            if name == refused:
                raise Refused(f"no permission on {scope}:{name}")

        report = run_import({"Alert": [allowed, refused]}, files, check_write)

        assert report["imported"] == [{"scope": "Alert", "name": allowed}]
        assert failed_keys(report) == [("Alert", refused, "Refused")]
        assert report["failed"][0]["error"] == f"no permission on Alert:{refused}"
        assert exists(db, "Alert", allowed)
        assert not exists(db, "Alert", refused)

    def test_wildcard_checks_each_document_of_the_source(self, db):
        """
        Test that when using a wildcard in the import list,
        each document of the source is checked by the check_write function.
        """
        names = [f"{PREFIX}a", f"{PREFIX}b"]
        files = {f"Alert/{name}.json": alert_file(name) for name in names}
        checked = []

        run_import({"Alert": [None]}, files, lambda scope, name: checked.append((scope, name)))

        assert sorted(checked) == [("Alert", name) for name in names]

    def test_each_port_of_a_ports_file_is_checked(self, db):
        """
        Test that each port within a Ports file is checked by the check_write function.
        """
        file_name = f"{PREFIX}ports"
        ports = {f"{PREFIX}ports/one": {"Label": "one"}, f"{PREFIX}ports/two": {"Label": "two"}}
        files = {f"Ports/{file_name}.json": json.dumps({"Ports": ports})}
        checked = []

        run_import({"Ports": [file_name]}, files, lambda scope, name: checked.append((scope, name)))

        assert sorted(checked) == [("Ports", name) for name in sorted(ports)]


class TestImporterPatternNames:
    @pytest.mark.parametrize("pattern", ["*", "?", "[ab]", "\\"])
    def test_pattern_name_is_refused_and_deletes_nothing(self, db, pattern):
        """
        Test that a document with a pattern name is refused by the import,
        and that no existing documents are deleted as a result.
        """
        existing = f"{PREFIX}existing"
        run_import({"Alert": [existing]}, {f"Alert/{existing}.json": alert_file(existing)})
        assert exists(db, "Alert", existing)

        name = f"{PREFIX}{pattern}"
        checked = []
        report = run_import(
            {"Alert": [name]},
            # The schema checks the Label, not the document key.
            {f"Alert/{name}.json": alert_file_with_label(name, existing)},
            lambda scope, doc_name: checked.append((scope, doc_name)),
        )

        assert not report["imported"]
        assert failed_keys(report) == [("Alert", name, "ImportException")]
        assert not checked
        assert exists(db, "Alert", existing)
        assert db.get({"Alert": {existing: "**"}})["Alert"][existing]["Title"] == existing


def run_export(objects: dict, check_read=None, recursive: bool = False) -> dict:
    from dal.tools.backup import Exporter

    exporter = Exporter(
        None, debug=False, recursive=recursive, write_files=False, check_read=check_read
    )
    return exporter.run(objects)


def import_alerts(*names: str) -> None:
    files = {f"Alert/{name}.json": alert_file(name) for name in names}
    assert len(run_import({"Alert": list(names)}, files)["imported"]) == len(names)


def refuse(scope: str, name: str = None):
    """A check_read refusing the scope (or only scope:name)."""

    def check(doc_scope, doc_name):
        if doc_scope == scope and name in (None, doc_name):
            raise Refused(f"no permission on {doc_scope}:{doc_name}")

    return check


class TestExporterCheckRead:
    def test_refused_object_is_reported_and_not_exported(self, db):
        """
        Test that an object that fails the check_read is reported and not exported.
        """
        allowed, refused = f"{PREFIX}allowed", f"{PREFIX}refused"
        import_alerts(allowed, refused)

        report = run_export({"Alert": [allowed, refused]}, refuse("Alert", refused))

        assert sorted(report["exported"]) == [f"Alert/{allowed}.json"]
        assert failed_keys(report) == [("Alert", refused, "Refused")]
        assert report["failed"][0]["error"] == f"no permission on Alert:{refused}"
        assert report["manifest"] == [f"Alert:{allowed}"]

    def test_wildcard_checks_each_object_and_lists_the_exported_ones(self, db):
        """
        Test that a wildcard export checks each object individually and lists only the exported ones.
        """
        allowed, refused = f"{PREFIX}allowed", f"{PREFIX}refused"
        import_alerts(allowed, refused)

        report = run_export({"Alert": [None]}, refuse("Alert", refused))

        ours = [line for line in report["manifest"] if line.startswith(f"Alert:{PREFIX}")]
        assert ours == [f"Alert:{allowed}"]
        assert f"Alert/{refused}.json" not in report["exported"]
        assert ("Alert", refused, "Refused") in failed_keys(report)

    def test_pattern_name_is_refused(self, db):
        """
        Test that an export with a pattern name (e.g., containing `*`) is refused.
        """
        import_alerts(f"{PREFIX}a")
        checked = []

        report = run_export(
            {"Alert": [f"{PREFIX}*"]}, lambda scope, name: checked.append((scope, name))
        )

        assert not report["exported"]
        assert failed_keys(report) == [("Alert", f"{PREFIX}*", "ExportException")]
        assert not report["manifest"]
        assert not report["exported"]


class TestExporterDependencies:
    FLOW = "flow_with_nodes_and_subflow"

    def test_recursive_export_checks_each_dependency(self, setup_test_data):
        """
        Test that a recursive export checks permissions on each dependency of a flow individually.
        """
        checked = []

        report = run_export(
            {"Flow": [self.FLOW]},
            lambda scope, name: checked.append((scope, name)),
            recursive=True,
        )

        assert not report["failed"]
        assert set(checked) == {
            ("Flow", self.FLOW),
            ("Node", "NodePub1"),
            ("Node", "NodeSub1"),
            ("Flow", "flow_with_duplicated_subflow"),
        }
        assert set(report["exported"]) == {
            f"Flow/{self.FLOW}.json",
            "Flow/flow_with_duplicated_subflow.json",
            "Node/NodePub1.json",
            "Node/NodeSub1.json",
        }
        assert report["manifest"] == [f"Flow:{self.FLOW}"]

    def test_refused_dependency_is_reported_and_not_exported(self, setup_test_data):
        """
        Test that a refused dependency is reported and not exported.
        """
        report = run_export({"Flow": [self.FLOW]}, refuse("Node"), recursive=True)

        assert sorted(failed_keys(report)) == [
            ("Node", "NodePub1", "Refused"),
            ("Node", "NodeSub1", "Refused"),
        ]
        assert not [path for path in report["exported"] if path.startswith("Node/")]
        assert f"Flow/{self.FLOW}.json" in report["exported"]
        assert report["manifest"] == [f"Flow:{self.FLOW}"]
