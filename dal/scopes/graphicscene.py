from dal.utils.project_metadata import ProjectSource

from .scope import Scope


class GraphicScene(Scope):
    """GraphicScene scope."""

    scope = "GraphicScene"

    def __init__(self, name, version="latest", new=False, db="global"):
        super().__init__(scope="GraphicScene", name=name, version=version, new=new, db=db)

    @classmethod
    def _import_dependencies(cls, data: dict, source: ProjectSource):
        ret = []
        errors = []
        for assets in data["AssetType"].values():
            for asset in assets.values():
                annotation_names = list(asset.get("Annotation", {}).keys())
                imported_annotations, annotation_errors = cls.get_class(
                    "Annotation"
                ).import_metadata(annotation_names, source)
                ret.extend(imported_annotations)
                errors.extend(annotation_errors)
        return ret, errors

    @classmethod
    def _dependencies(cls, scope):
        ret = [("Package", package_name) for package_name in ("maps", "meshes", "point_clouds")]

        for asset_type in scope.AssetType.values():
            for asset in asset_type.AssetName.values():
                for key in asset.Annotation:
                    ret.append(("Annotation", key))
        return ret
