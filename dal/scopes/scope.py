"""
Copyright (C) Mov.ai  - All Rights Reserved
Unauthorized copying of this file, via any medium is strictly prohibited
Proprietary and confidential

Developers:
- Manuel Silva (manuel.silva@mov.ai) - 2020
- Tiago Paulino (tiago@mov.ai) - 2020

Attributes:
    SCOPES_TO_VALIDATE: List of scopes that will be validated before writing into redis.

"""
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Dict, List, Optional, Set, Tuple
import json
import os
from functools import cached_property
from dal import scopes
from dal.utils.project_metadata import ProjectSource, from_path
from movai_core_shared.exceptions import (
    AlreadyExist,
    DoesNotExist,
    ExportException,
    ImportException,
)
from .structures import Struct
from dal.movaidb import MovaiDB
from dal.movaidb.database import is_exact_key
from dal.movaidb.db_schema import DBSchema
from movai_core_shared.logger import Log

LOGGER = Log.get_logger(__name__)

# Called with (scope, name) before a document is exported; raises to refuse the read.
ReadCheck = Callable[[str, str], None]

SCOPES_TO_VALIDATE: List[str] = ["Translation", "Alert", "Node"]

# {(db, scope): {name: [keys]}} while Scope.batch_reads() is active
_KEYS_INDEX: ContextVar = ContextVar("scope_keys_index", default=None)


class Scope(Struct):
    """Scope main class.

    Attributes:
        validator (JsonValidator): Validator for the scope

    """

    permissions = ["create", "read", "update", "delete"]

    validator = None

    @classmethod
    def get_validator(cls):
        """Lazy-load validator only when actually needed.

        If a subclass defines its own validator, use that instead.
        """
        # Check if this specific class has its own validator
        if "validator" in cls.__dict__ and cls.__dict__["validator"] is not None:
            return cls.__dict__["validator"]

        # Otherwise, lazy-load the default validator
        if cls.validator is None:
            from dal.validation.validator import JsonValidator

            cls.validator = JsonValidator()
        return cls.validator

    def __init__(self, scope, name, version, new=False, db="global"):
        self.__dict__["name"] = name
        self.__dict__["scope"] = scope

        template_struct = DBSchema()[scope]

        # we then need to get this from database!!!!
        self.__dict__["struct"] = template_struct

        struct = dict()
        struct[name] = template_struct["$name"]
        super().__init__(scope, struct, {}, db)

        if new:
            if self.movaidb.exists_by_args(scope=scope, Name=name):
                raise AlreadyExist(
                    "%s %s already exists, to edit dont send the 'new' flag" % (scope, name)
                )
        else:
            index = Scope._scope_index(self.movaidb, db, scope)
            # not in the index may also mean created after its scope was indexed
            if (index is None or name not in index) and not self.movaidb.exists_by_args(
                scope=scope, Name=name
            ):
                raise DoesNotExist(
                    f"{name} does not exist yet. If you wish to create please use 'new=True'"
                )

    @staticmethod
    @contextmanager
    def batch_reads():
        """
        Read documents with fewer requests to Redis while this is active.

        While this is active, the keys of each scope are indexed
        with one scan when first needed: Scope then checks a document exists in that index,
        and get_dict() reads it with one MGET of its keys.

        Documents written while this is active may be read without their newest keys, so
        it should only wrap a short sequence of reads, like a validation.
        """
        token = _KEYS_INDEX.set({})
        try:
            yield
        finally:
            _KEYS_INDEX.reset(token)

    @staticmethod
    def names(scope: str, db: str = "global") -> Set[str]:
        """Return the names of all the documents of a scope."""
        movaidb = MovaiDB(db)
        index = Scope._scope_index(movaidb, db, scope)
        if index is not None:
            return set(index)

        return set(Scope._read_scope_keys(movaidb, scope))

    @staticmethod
    def _scope_index(movaidb: MovaiDB, db: str, scope: str) -> Optional[Dict[str, List[str]]]:
        """Return the keys of the documents of a scope while batch_reads() is active."""
        index = _KEYS_INDEX.get()
        if index is None:
            return None

        if (db, scope) not in index:
            index[(db, scope)] = Scope._read_scope_keys(movaidb, scope)
        return index[(db, scope)]

    @staticmethod
    def _read_scope_keys(movaidb: MovaiDB, scope: str) -> Dict[str, List[str]]:
        """Find the keys of the documents of a scope, by document name."""
        keys_by_name: Dict[str, Set[str]] = {}
        for key in movaidb.find_keys(f"{scope}:*"):
            # keys have the format <scope>:<name>,<attribute>...
            name = re.split("[:,]", key)[1]
            # SCAN can return the same key more than once
            keys_by_name.setdefault(name, set()).add(key)

        # in the order MovaiDB.get reads them
        return {name: sorted(keys, key=str.lower) for name, keys in keys_by_name.items()}

    @cached_property
    def _movai_db_global(self):
        """Instantiates the global MovaiDB object, caching it."""
        return MovaiDB()

    def transform_before_update(self, source_data: dict):
        """
        Transforms data into internal format

        Args:
            source_data (dict): Data to transform.

        Default: do nothing.
        """
        return source_data

    def calc_scope_update(self, old_dict: dict, new_dict: dict):
        """Calc the objects differences and returns list with dict keys to delete/set.

        Args:
            old_dict (dict): Old scope dictionary.
            new_dict (dict): New scope dictionary.

        Raises:
            SchemaTypeNotKnown: If the scope is not known to the validator.
            ValueError: If the data does not conform to the schema.

        """
        self.validate_format(self.scope, new_dict)
        structure = self.__dict__.get("struct").get("$name")
        return self._movai_db_global.calc_scope_update(old_dict, new_dict, structure)

    def remove(self, force=True):
        """Removes Scope"""
        result = self.movaidb.unsafe_delete({self.scope: {self.name: "**"}})
        return result

    def remove_partial(self, dict_key):
        """Remove Scope key"""
        result = self.movaidb.unsafe_delete({self.scope: {self.name: dict_key}})
        return result

    def get_dict(self):
        """Returns the full dictionary of the scope from db"""
        index = Scope._scope_index(self.movaidb, self.db, self.scope)
        # the keys MovaiDB.get finds with the pattern <scope>:<name>,*
        prefix = f"{self.scope}:{self.name},"
        keys = [key for key in (index or {}).get(self.name, []) if key.startswith(prefix)]
        if keys:
            result = self.movaidb.get_from_keys(keys)
        else:
            result = self.movaidb.get({self.scope: {self.name: "**"}})
        attrs, lists, hashs = self.get_attributes(self.struct)
        for list_name in lists:
            if list_name not in result[self.scope][self.name]:
                result[self.scope][self.name][list_name] = []
        for hash_name in hashs:
            if hash_name not in result[self.scope][self.name]:
                result[self.scope][self.name][hash_name] = {}

        for attr in attrs:
            if attr not in result[self.scope][self.name]:
                result[self.scope][self.name][attr] = ""

        return result

    def has_scope_permission(self, user, permission) -> bool:
        if not user.has_permission(
            self.scope, "{prefix}.{permission}".format(prefix=self.name, permission=permission)
        ):
            if not user.has_permission(self.scope, permission):
                return False
        return True

    def get_value(self, key: str, default: any = False) -> any:
        try:
            value = self.__getattribute__(key)
        except AttributeError:
            value = default

        return value

    @classmethod
    def get_all(cls, db="global"):
        names_list = []
        try:
            for elem in MovaiDB(db).search_by_args(cls.scope, Name="*")[0][cls.scope]:
                names_list.append(elem)
        except KeyError:
            pass  # when does not exist
        return names_list

    @classmethod
    def _validate_content(cls, data: dict, name=""):
        """Validate scope data.

        Here we validate what cannot be validated by the JSON schema and requires custom logic.

        """

    @classmethod
    def validate_format(cls, scope, data: dict, name=""):
        """Check if the data is in a valid format for this scope.

        Raises:
            SchemaTypeNotKnown: If the scope is not known to the validator.
            ValueError: If the data does not conform to the schema.

        """
        if scope in SCOPES_TO_VALIDATE:
            cls.get_validator().validate(scope, data)
            cls._validate_content(data, name)

    @staticmethod
    def get_class(scope):
        """Retrieve a scope class by its name.

        Args:
            scope (str): Name of the scope class to retrieve.

        Returns:
            type: The class associated with the specified scope.

        Raises:
            DoesNotExist: If the specified scope does not exist.
        """
        try:
            return getattr(scopes, scope)
        except AttributeError as exc:
            raise DoesNotExist(f"Scope does not exist: {scope}") from exc

    @classmethod
    def _import_dependencies(cls, data: dict, source: ProjectSource):
        """Import dependencies associated with the provided metadata.

        This is a default implementation that does not import any dependencies.
        Subclasses can override this method to handle scope-specific dependencies.

        Args:
            data (dict): Metadata of the object being imported.
            source (ProjectSource): Source from which dependencies are imported.

        Returns:
            list: Imported dependency results.
            list: Errors.
        """
        return [], []

    @classmethod
    def _update_metadata(cls, data: dict, file_path: str, source: ProjectSource) -> dict:
        """Update metadata before importing it.

        This is a default implementation that returns the metadata unchanged.
        Subclasses can override this method to perform scope-specific updates.

        Args:
            data (dict): Metadata to update.
            file_path (str): Path to the metadata file.
            source (ProjectSource): Source containing the metadata.

        Returns:
            dict: Updated metadata.
        """
        return data

    @classmethod
    def import_metadata(cls, names, source: ProjectSource, recursive=False):
        """Import metadata for the specified objects.

        Reads metadata files from the provided source, extracts the relevant
        object metadata, optionally imports dependencies, and applies
        scope-specific metadata updates.

        Args:
            names: Names of the objects to import.
            source (ProjectSource): Source from which metadata is imported.
            recursive (bool, optional): Whether to import object dependencies.
                Defaults to False.

        Returns:
            list: A list of tuples containing the object name, JSON metadata,
            and metadata file path.
        """
        ret = []
        scope_name = cls.__name__

        files, errors = source.get_files(scope_name, names)
        for name, file_path in files:
            try:
                json_data = source._read_json(file_path)
                data = json_data[scope_name][name]

                if recursive:
                    dependencies, dep_errors = cls._import_dependencies(data, source)
                    ret.extend(dependencies)
                    errors.extend(dep_errors)

                json_data[scope_name][name] = cls._update_metadata(data, file_path, source)

                ret.append((name, json_data, file_path, None))
            except ImportException as exc:
                errors.append((name, exc))

        return ret, errors

    @classmethod
    def _export_extra_files(cls, scope, name: str):
        """Collect additional files associated with an object for export.

        This is a default implementation that returns no additional files.
        Subclasses can override this method to include scope-specific files.

        Args:
            scope: Object whose additional files are being exported.
            name (str): Name of the object being exported.

        Returns:
            dict: A mapping of relative file paths to file contents.
        """
        return {}

    @classmethod
    def _dependencies(cls, scope) -> List[Tuple[str, str]]:
        """List the documents an object depends on, to export them with it.

        This is a default implementation that returns no dependencies.
        Subclasses can override this method to list scope-specific dependencies.

        Args:
            scope: Object whose dependencies are listed.

        Returns:
            list: The (scope, name) of each dependency.
        """
        return []

    @classmethod
    def _export_dependencies(cls, scope, check_read: Optional[ReadCheck] = None):
        """Export the dependencies of an object (not their own dependencies).

        Args:
            scope: Object whose dependencies are being exported.
            check_read: Passed to export_metadata for each dependency.

        Returns:
            dict: A mapping of relative file paths to serialized file contents.
            list: The dependencies that failed to export.
        """
        exported = {}
        failed = []
        for dependency_scope, dependency_name in dict.fromkeys(cls._dependencies(scope)):
            files, errors = cls.get_class(dependency_scope).export_metadata(
                [dependency_name], check_read=check_read
            )
            exported.update(files)
            failed.extend(errors)
        return exported, failed

    @classmethod
    def manifest_name(cls, name: str) -> str:
        """Return the name a manifest uses to import the object (its metadata file)."""
        return name

    @classmethod
    def _check_export(cls, name: str, check_read: Optional[ReadCheck] = None) -> None:
        """Raise if the document cls:name must not be exported."""
        if not is_exact_key(name):
            # The database would read the name as a key pattern, matching other documents.
            raise ExportException(
                f"Invalid name {cls.__name__}:{name}, it can't contain * ? [ or \\"
            )
        if check_read is not None:
            check_read(cls.__name__, name)

    @staticmethod
    def _export_failure(scope_name: str, name: str, message: str, exc: Exception) -> dict:
        return {
            "scope": scope_name,
            "name": name,
            "error": message,
            "error_type": type(exc).__name__,
        }

    @classmethod
    def clean_data(cls, data):
        """Remove internal fields and serialize metadata to formatted JSON.

        Removes fields that should not be included in exported JSON. Handles
        the deprecated Dummy field by setting Remappable and Launch to False
        when Dummy is True.

        Args:
            data (dict): Metadata dictionary to clean and serialize.

        Returns:
            str: JSON-formatted metadata with sorted keys and four-space indentation.

        Note:
            The input dictionary is modified in place.
        """
        b = data
        for _ in range(2):
            b = next(iter(b.values()))

        for key in (
            "_schema_version",
            "relations",
            "InstallPath",
            "Code",
            "Yaml",
            "Translations",
        ):
            b.pop(key, None)

        # Keep compatibility with the deprecated Dummy field.
        if b.pop("Dummy", None) is True:
            b["Remappable"] = False
            b["Launch"] = False

        return json.dumps(data, sort_keys=True, indent=4)

    @classmethod
    def export_metadata(cls, names, recursive=False, check_read: Optional[ReadCheck] = None):
        """Export metadata and associated files for the specified objects.

        Instantiates each object, collects its additional files, optionally
        exports its dependencies, and serializes its metadata to JSON.

        Args:
            names (iterable[str]): Names or paths of the objects to export.
            recursive (bool, optional): Whether to export object dependencies.
                Defaults to False.
            check_read (optional): Called with (scope, name) before each object,
                dependencies included, is read. If it raises, the object is not
                exported and is reported as failed.

        Returns:
            dict: A mapping of relative file paths to serialized file contents.

        Raises:
            ExportException: If an object cannot be found or instantiated.

        Note:
            Object names are normalized using from_path() before export.
            Duplicate JSON paths are skipped.
        """
        exported = {}
        failed = []
        scope_name = cls.__name__

        for name in names:
            name = from_path(name)

            json_path = os.path.join(scope_name, f"{name}.json")
            if json_path in exported:
                continue

            try:
                cls._check_export(name, check_read)
            except Exception as e:  # pylint: disable=broad-except
                LOGGER.warning("Not exporting %s:%s - %s", scope_name, name, e)
                failed.append(cls._export_failure(scope_name, name, str(e), e))
                continue

            try:
                obj = cls(name)  # pylint: disable=no-value-for-parameter
            except Exception as e:
                msg = f"Can't find {scope_name}:{name} - (Exc: {e})"
                LOGGER.error(msg)
                failed.append(cls._export_failure(scope_name, name, msg, e))
                continue

            exported.update(cls._export_extra_files(obj, name))

            if recursive:
                dependency_files, dependency_failures = cls._export_dependencies(obj, check_read)
                exported.update(dependency_files)
                failed.extend(dependency_failures)

            data = cls._export_json(obj)

            if data is not None:
                exported[json_path] = data
        return exported, failed

    @classmethod
    def _export_json(cls, scope: "Scope") -> Optional[str]:
        """Serialize an object's metadata for export.

        Subclasses can override this method to skip the metadata JSON file
        (by returning None) when the object is fully represented by the
        files returned from `_export_extra_files`.

        Args:
            scope: Object whose metadata is being exported.

        Returns:
            str | None: Serialized JSON metadata, or None to skip it.
        """
        return cls.clean_data(scope.get_dict())
