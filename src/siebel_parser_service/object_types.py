from dataclasses import dataclass


@dataclass(frozen=True)
class ObjectTypeSpec:
    object_type: str
    tags: tuple[str, ...]


OBJECT_TYPE_SPECS = (
    ObjectTypeSpec("BC", ("BUSINESS_COMPONENT", "BUSINESS_COMP", "BusinessComp")),
    ObjectTypeSpec("BS", ("BUSINESS_SERVICE", "BusinessService")),
    ObjectTypeSpec("WORKFLOW", ("WORKFLOW_PROCESS", "WorkflowProcess")),
    ObjectTypeSpec("BO", ("BUSINESS_OBJECT", "BusinessObject")),
    ObjectTypeSpec("TABLE", ("TABLE", "Table")),
    ObjectTypeSpec("INTEGRATION_OBJECT", ("INTEGRATION_OBJECT", "IntegrationObject")),
    ObjectTypeSpec("APPLET", ("APPLET", "Applet")),
    ObjectTypeSpec("VIEW", ("VIEW", "View")),
    ObjectTypeSpec("RUNTIME_EVENT", ("RUNTIME_EVENT", "RuntimeEvent")),
)

SUPPORTED_OBJECT_TYPES = tuple(spec.object_type for spec in OBJECT_TYPE_SPECS)
TAG_TO_OBJECT_TYPE = {
    tag.upper(): spec.object_type
    for spec in OBJECT_TYPE_SPECS
    for tag in spec.tags
}


def normalize_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].upper()

