import hashlib
import html
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as ET

from .models import ExtractedObject
from .object_types import SUPPORTED_OBJECT_TYPES, TAG_TO_OBJECT_TYPE, normalize_tag

# Bump this version whenever normalized SIF metadata rules change. It is part of
# the immutable revision fingerprint so a fixed extractor never reuses an old,
# semantically incomplete snapshot for identical source XML.
SIF_EXTRACTOR_VERSION = "2.0.0"


@dataclass(frozen=True)
class _RawElement:
    content: str
    start_line: int


_RAW_ATTRIBUTE_TEMPLATE = r"(?<![\w:.-]){name}\s*=\s*([\"'])(.*?)\1"


def _find_xml_tag_end(value: str, start: int = 0) -> int | None:
    quote: str | None = None
    for index in range(start, len(value)):
        character = value[index]
        if quote is not None:
            if character == quote:
                quote = None
        elif character in {'"', "'"}:
            quote = character
        elif character == ">":
            return index + 1
    return None


def _iter_raw_elements(sif_path: str | Path, tag: str) -> Iterator[_RawElement]:
    """Yield exact XML element text without XML attribute whitespace normalization."""
    start_pattern = re.compile(rf"<{re.escape(tag)}(?=[\s>])", re.IGNORECASE)
    end_tag = f"</{tag}>"
    end_tag_upper = end_tag.upper()
    buffer = ""
    buffer_start_line = 1
    capturing = False
    keep_tail = len(tag) + 4

    with Path(sif_path).open("r", encoding="utf-8-sig", newline="") as source:
        while True:
            chunk = source.read(64 * 1024)
            if chunk:
                buffer += chunk

            while buffer:
                if not capturing:
                    match = start_pattern.search(buffer)
                    if match is None:
                        if not chunk:
                            buffer = ""
                            break
                        discard_count = max(0, len(buffer) - keep_tail)
                        discarded = buffer[:discard_count]
                        buffer_start_line += discarded.count("\n")
                        buffer = buffer[discard_count:]
                        break
                    discarded = buffer[:match.start()]
                    buffer_start_line += discarded.count("\n")
                    buffer = buffer[match.start():]
                    capturing = True

                opening_end = _find_xml_tag_end(buffer)
                if opening_end is None:
                    break
                if buffer[:opening_end].rstrip().endswith("/>"):
                    raw_element = buffer[:opening_end]
                    yield _RawElement(raw_element, buffer_start_line)
                    buffer_start_line += raw_element.count("\n")
                    buffer = buffer[opening_end:]
                    capturing = False
                    continue

                end_index = buffer.upper().find(end_tag_upper, opening_end)
                if end_index < 0:
                    break
                end_index += len(end_tag)
                raw_element = buffer[:end_index]
                yield _RawElement(raw_element, buffer_start_line)
                buffer_start_line += raw_element.count("\n")
                buffer = buffer[end_index:]
                capturing = False

            if not chunk:
                break

    if capturing:
        raise ValueError(f"unterminated <{tag}> element in {sif_path}")


def _raw_attribute(element: _RawElement, name: str) -> tuple[str | None, int | None, int | None]:
    pattern = re.compile(
        _RAW_ATTRIBUTE_TEMPLATE.format(name=re.escape(name)),
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(element.content)
    if match is None:
        return None, None, None
    raw_value = match.group(2)
    value = html.unescape(raw_value)
    start_line = element.start_line + element.content[:match.start(2)].count("\n")
    end_line = start_line + raw_value.count("\n")
    return value, start_line, end_line


def _iter_raw_business_services(sif_path: str | Path) -> Iterator[tuple[str, _RawElement, list[dict]]]:
    for business_service in _iter_raw_elements(sif_path, "BUSINESS_SERVICE"):
        object_name, _, _ = _raw_attribute(business_service, "NAME")
        if not object_name:
            raise ValueError("BUSINESS_SERVICE element is missing NAME")
        scripts = []
        for script in _iter_raw_elements_from_text(
            business_service,
            "BUSINESS_SERVICE_SERVER_SCRIPT",
        ):
            script_name, _, _ = _raw_attribute(script, "NAME")
            language, _, _ = _raw_attribute(script, "PROGRAM_LANGUAGE")
            code, start_line, end_line = _raw_attribute(script, "SCRIPT")
            scripts.append({
                "name": script_name,
                "method_name": script_name,
                "language": language,
                "code": code or "",
                "start_line": start_line,
                "end_line": end_line,
            })
        yield object_name, business_service, scripts


def _iter_raw_elements_from_text(parent: _RawElement, tag: str) -> Iterator[_RawElement]:
    start_pattern = re.compile(rf"<{re.escape(tag)}(?=[\s>])", re.IGNORECASE)
    end_tag = f"</{tag}>"
    end_tag_upper = end_tag.upper()
    position = 0
    while True:
        match = start_pattern.search(parent.content, position)
        if match is None:
            return
        opening_end = _find_xml_tag_end(parent.content, match.end())
        if opening_end is None:
            raise ValueError(f"unterminated opening <{tag}> inside BUSINESS_SERVICE")
        if parent.content[match.start():opening_end].rstrip().endswith("/>"):
            end_index = opening_end
        else:
            end_index = parent.content.upper().find(end_tag_upper, opening_end)
            if end_index >= 0:
                end_index += len(end_tag)
        if end_index < 0:
            raise ValueError(f"unterminated <{tag}> inside BUSINESS_SERVICE")
        start_line = parent.start_line + parent.content[:match.start()].count("\n")
        yield _RawElement(parent.content[match.start():end_index], start_line)
        position = end_index


def _attribute(element: Element, name: str) -> str | None:
    return element.get(name) or element.get(name.upper()) or element.get(name.title())


def _attributes(element: Element) -> dict[str, str]:
    return {key.lower(): value for key, value in element.attrib.items()}


def _children(element: Element, *tags: str) -> list[Element]:
    expected = {tag.upper() for tag in tags}
    return [child for child in element.iter() if normalize_tag(child.tag) in expected]


def _extract_bc(element: Element) -> dict:
    fields = []
    for field in _children(element, "FIELD"):
        fields.append({
            "name": _attribute(field, "NAME"),
            "type": _attribute(field, "TYPE") or "Text",
            "length": _attribute(field, "LENGTH") or "",
            "join": _attribute(field, "JOIN") or "",
            "picklist": _attribute(field, "PICKLIST") or "",
            "calculated": _attribute(field, "CALCULATED") or "",
            "column": _attribute(field, "COLUMN") or "",
        })
    return {
        "table_name": _attribute(element, "TABLE"),
        "fields": fields,
        "attributes": _attributes(element),
    }


def _extract_bs(element: Element, preserved_scripts: list[dict] | None = None) -> dict:
    methods = []
    for method in _children(element, "BUSINESS_SERVICE_METHOD"):
        arguments = []
        for arg in _children(method, "BUSINESS_SERVICE_METHOD_ARG"):
            arguments.append({
                "name": _attribute(arg, "NAME"),
                "data_type": _attribute(arg, "DATA_TYPE"),
                "type": _attribute(arg, "TYPE"),
                "optional": _attribute(arg, "OPTIONAL"),
                "storage_type": _attribute(arg, "STORAGE_TYPE"),
                "default_value": _attribute(arg, "DEFAULT_VALUE"),
                "attributes": _attributes(arg),
            })
        methods.append({
            "name": _attribute(method, "NAME"),
            "arguments": arguments,
            "attributes": _attributes(method),
        })

    scripts = preserved_scripts or []
    if preserved_scripts is None:
        for script in _children(element, "BUSINESS_SERVICE_SERVER_SCRIPT"):
            scripts.append({
                "name": _attribute(script, "NAME"),
                "method_name": _attribute(script, "NAME"),
                "language": _attribute(script, "PROGRAM_LANGUAGE"),
                "code": html.unescape(_attribute(script, "SCRIPT") or ""),
                "start_line": None,
                "end_line": None,
            })
    return {
        "class_name": _attribute(element, "CLASS"),
        "cache": _attribute(element, "CACHE"),
        "external_use": _attribute(element, "EXTERNAL_USE"),
        "methods": methods,
        "scripts": scripts,
        "script_language": next((item["language"] for item in scripts if item["language"]), None),
        "attributes": _attributes(element),
    }


def _extract_workflow(element: Element) -> dict:
    properties = []
    for prop in _children(element, "WF_PROCESS_PROP"):
        properties.append({
            "name": _attribute(prop, "NAME"),
            "data_type": _attribute(prop, "DATA_TYPE"),
            "inout": _attribute(prop, "INOUT"),
            "access_mode": _attribute(prop, "ACCESS_MODE"),
            "default_value": _attribute(prop, "DEFAULT_STRING"),
            "business_component": _attribute(prop, "BUSINESS_COMPONENT"),
            "integration_object": _attribute(prop, "INTEGRATION_OBJECT"),
            "attributes": _attributes(prop),
        })

    steps = []
    connectors = []
    for step in _children(element, "WF_STEP"):
        step_name = _attribute(step, "NAME")
        input_arguments = []
        output_arguments = []
        for argument in _children(step, "WF_STEP_I_O_ARGUMENT"):
            argument_data = {
                "name": _attribute(argument, "NAME"),
                "direction": _attribute(argument, "INPUT_FLAG"),
                "input_argument": _attribute(argument, "INPUT_ARG"),
                "output_argument": _attribute(argument, "OUTPUT_ARG"),
                "property_name": _attribute(argument, "PROPERTY_NAME"),
                "type": _attribute(argument, "TYPE"),
                "value": _attribute(argument, "VALUE_SEARCH_SPECIFICATION"),
                "expression": _attribute(argument, "EXPRESSION"),
                "sequence": _attribute(argument, "SEQUENCE"),
                "business_component": _attribute(argument, "BUSINESS_COMPONENT"),
                "business_component_field": _attribute(argument, "BUSINESS_COMPONENT_FIELD"),
                "attributes": _attributes(argument),
            }
            if argument_data["direction"] == "O":
                output_arguments.append(argument_data)
            else:
                input_arguments.append(argument_data)

        branches = []
        for branch in _children(step, "WF_STEP_BRANCH"):
            criteria = []
            for criterion in _children(branch, "WF_BRANCH_CRITERIA"):
                values = []
                for value in _children(criterion, "WF_BRANCH_CRITERIA_VALUE"):
                    values.append({
                        "name": _attribute(value, "NAME"),
                        "value": (
                            _attribute(value, "LO_CHAR1")
                            or _attribute(value, "LO_NUM1")
                            or _attribute(value, "LO_DATE1")
                        ),
                        "sequence": _attribute(value, "SEQUENCE"),
                        "attributes": _attributes(value),
                    })
                criteria.append({
                    "name": _attribute(criterion, "NAME"),
                    "compare_to": _attribute(criterion, "COMPARE_TO"),
                    "operation": _attribute(criterion, "OPERATION"),
                    "property_name": _attribute(criterion, "PROPERTY_NAME"),
                    "sequence": _attribute(criterion, "SEQUENCE"),
                    "values": values,
                    "attributes": _attributes(criterion),
                })
            branch_data = {
                "name": _attribute(branch, "NAME"),
                "type": _attribute(branch, "TYPE"),
                "to_step_name": _attribute(branch, "TO_STEP_NAME"),
                "expression": _attribute(branch, "EXPRESSION"),
                "criteria": criteria,
                "attributes": _attributes(branch),
            }
            branches.append(branch_data)
            if branch_data["to_step_name"]:
                connectors.append({
                    "from_step": step_name,
                    "to_step": branch_data["to_step_name"],
                    "condition": branch_data["expression"],
                    "branch_name": branch_data["name"],
                    "branch_type": branch_data["type"],
                    "criteria": criteria,
                })
        steps.append({
            "name": step_name,
            "type": _attribute(step, "TYPE"),
            "inactive": _attribute(step, "INACTIVE"),
            "business_service_name": (
                _attribute(step, "BUSINESS_SERVICE_NAME")
                or _attribute(step, "BUSINESS_SERVICE")
            ),
            "business_service_method": _attribute(step, "BUSINESS_SERVICE_METHOD"),
            "subprocess_name": _attribute(step, "SUBPROCESS_NAME"),
            "business_component": _attribute(step, "BUSINESS_COMPONENT"),
            "operation": _attribute(step, "OPERATION"),
            "input_arguments": input_arguments,
            "output_arguments": output_arguments,
            "branches": branches,
            "attributes": _attributes(step),
        })
    return {
        "process_name": _attribute(element, "PROCESS_NAME"),
        "workflow_mode": _attribute(element, "WORKFLOW_MODE"),
        "status": _attribute(element, "STATUS"),
        "properties": properties,
        "steps": steps,
        "connectors": connectors,
        "attributes": _attributes(element),
    }


def _extract_generic(element: Element) -> dict:
    child_counts: dict[str, int] = {}
    named_children = []
    for child in list(element):
        tag = normalize_tag(child.tag)
        child_counts[tag] = child_counts.get(tag, 0) + 1
        child_name = _attribute(child, "NAME")
        if child_name:
            named_children.append({"type": tag, "name": child_name})
    return {
        "attributes": _attributes(element),
        "child_counts": child_counts,
        "named_children": named_children,
    }


def _extract_table(element: Element) -> dict:
    columns = []
    for column in _children(element, "COLUMN"):
        columns.append({
            "name": _attribute(column, "NAME"),
            "physical_name": _attribute(column, "PHYSICAL_NAME") or _attribute(column, "NAME"),
            "type": _attribute(column, "TYPE"),
            "length": _attribute(column, "LENGTH"),
            "precision": _attribute(column, "PRECISION"),
            "scale": _attribute(column, "SCALE"),
            "nullable": _attribute(column, "NULLABLE"),
            "default": _attribute(column, "DEFAULT"),
        })
    indexes = []
    for index in _children(element, "INDEX"):
        indexes.append({
            "name": _attribute(index, "NAME"),
            "unique": _attribute(index, "UNIQUE"),
            "primary": _attribute(index, "PRIMARY"),
            "attributes": _attributes(index),
        })
    return {
        "table_name": _attribute(element, "PHYSICAL_NAME") or _attribute(element, "NAME"),
        "columns": columns,
        "indexes": indexes,
        "attributes": _attributes(element),
    }


def _extract_integration_object(element: Element) -> dict:
    components: list[dict[str, Any]] = []
    for component in _children(element, "INTEGRATION_COMPONENT"):
        fields = [
            {
                "name": _attribute(field, "NAME"),
                "external_name": _attribute(field, "EXTERNAL_NAME"),
                "data_type": _attribute(field, "DATA_TYPE"),
                "length": _attribute(field, "LENGTH"),
            }
            for field in _children(component, "INTEGRATION_COMPONENT_FIELD")
        ]
        components.append({
            "name": _attribute(component, "NAME"),
            "business_component": _attribute(component, "BUSINESS_COMPONENT"),
            "parent_component": _attribute(component, "PARENT_INTEGRATION_COMPONENT"),
            "fields": fields,
        })
    return {
        "components": components,
        "fields": [field for component in components for field in component["fields"]],
        "attributes": _attributes(element),
    }


def _extract_ui_object(element: Element) -> dict:
    metadata = _extract_generic(element)
    metadata["business_component"] = _attribute(element, "BUSINESS_COMPONENT")
    metadata["business_object"] = _attribute(element, "BUSINESS_OBJECT")
    metadata["applets"] = [
        _attribute(child, "APPLET") or _attribute(child, "NAME")
        for child in _children(element, "VIEW_WEB_TEMPLATE_ITEM", "SCREEN_VIEW")
        if _attribute(child, "APPLET") or _attribute(child, "NAME")
    ]
    return metadata


def iter_objects(
    sif_path: str | Path,
    object_types: Iterable[str] | None = None,
    object_names: Iterable[str] | None = None,
) -> Iterator[ExtractedObject]:
    allowed_types = {value.upper() for value in (object_types or SUPPORTED_OBJECT_TYPES)}
    unsupported = allowed_types.difference(SUPPORTED_OBJECT_TYPES)
    if unsupported:
        raise ValueError(f"unsupported object types: {', '.join(sorted(unsupported))}")
    allowed_names = set(object_names or ())
    raw_business_services = (
        _iter_raw_business_services(sif_path) if "BS" in allowed_types else None
    )

    occurrence: dict[tuple[str, str], int] = {}
    for _, element in ET.iterparse(sif_path, events=("end",)):
        object_type = TAG_TO_OBJECT_TYPE.get(normalize_tag(element.tag))
        if object_type is None:
            continue
        raw_business_service = None
        if object_type == "BS" and raw_business_services is not None:
            try:
                raw_business_service = next(raw_business_services)
            except StopIteration as error:
                raise ValueError("raw BUSINESS_SERVICE stream ended before XML stream") from error
        if object_type not in allowed_types:
            element.clear()
            continue
        object_name = _attribute(element, "NAME")
        if not object_name or (allowed_names and object_name not in allowed_names):
            element.clear()
            continue

        if raw_business_service is not None:
            raw_name, raw_element, preserved_scripts = raw_business_service
            if raw_name != object_name:
                raise ValueError(
                    f"BUSINESS_SERVICE source alignment failed: XML={object_name!r}, raw={raw_name!r}"
                )
            raw_xml = raw_element.content
        else:
            preserved_scripts = None
            raw_xml = ET.tostring(element, encoding="unicode")
        key = (object_type, object_name)
        occurrence[key] = occurrence.get(key, 0) + 1
        source_locator = f"{object_type}:{object_name}#{occurrence[key]}"

        if object_type == "BC":
            metadata = _extract_bc(element)
        elif object_type == "BS":
            metadata = _extract_bs(element, preserved_scripts)
        elif object_type == "WORKFLOW":
            metadata = _extract_workflow(element)
        elif object_type == "TABLE":
            metadata = _extract_table(element)
        elif object_type == "INTEGRATION_OBJECT":
            metadata = _extract_integration_object(element)
        elif object_type in {"APPLET", "VIEW"}:
            metadata = _extract_ui_object(element)
        else:
            metadata = _extract_generic(element)

        metadata["extractor_version"] = SIF_EXTRACTOR_VERSION
        source_hash = hashlib.sha256(
            f"{SIF_EXTRACTOR_VERSION}\0{raw_xml}".encode()
        ).hexdigest()

        yield ExtractedObject(
            object_type=object_type,
            object_name=object_name,
            raw_xml=raw_xml,
            source_hash=source_hash,
            source_locator=source_locator,
            metadata=metadata,
        )
        element.clear()


def extract_objects(
    sif_path: str | Path,
    object_types: Iterable[str] | None = None,
    object_names: Iterable[str] | None = None,
) -> list[ExtractedObject]:
    """Compatibility helper for callers that explicitly need a materialized list."""
    return list(iter_objects(sif_path, object_types, object_names))
