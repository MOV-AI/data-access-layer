from dal.utils.project_metadata import PLACEHOLDER_RE, ProjectSource

from .scope import Scope


class TaskTemplate(Scope):
    """TaskTemplate scope."""

    scope = "TaskTemplate"

    def __init__(self, name, version="latest", new=False, db="global"):
        super().__init__(scope="TaskTemplate", name=name, version=version, new=new, db=db)

    @classmethod
    def _import_dependencies(cls, data: dict, source: ProjectSource):
        ret = []
        errors = []
        callbacks = [
            data["ScoringFunction"],
            data["GenericScoringFunction"],
            data["TaskFilter"],
        ]
        callbacks = [
            callback_name for callback_name in callbacks if not PLACEHOLDER_RE.search(callback_name)
        ]

        if callbacks:
            imported_callbacks, callback_errors = cls.get_class("Callback").import_metadata(
                callbacks, source
            )
            ret.extend(imported_callbacks)
            errors.extend(callback_errors)

        shared_data = data["SharedData"]

        if shared_data:
            imported_shareddatatemplates, shareddatatemplate_errors = cls.get_class(
                "SharedDataTemplate"
            ).import_metadata(shared_data.keys(), source)
            ret.extend(imported_shareddatatemplates)
            errors.extend(shareddatatemplate_errors)
        return ret, errors

    @classmethod
    def _dependencies(cls, scope):
        ret = []
        for key in ("ScoringFunction", "GenericScoringFunction", "TaskFilter"):
            name = getattr(scope, key)
            # Same filter as _import_dependencies: a placeholder is not a callback.
            if name and not PLACEHOLDER_RE.search(name):
                ret.append(("Callback", name))

        ret.extend(("SharedDataTemplate", name) for name in scope.SharedData)
        return ret
