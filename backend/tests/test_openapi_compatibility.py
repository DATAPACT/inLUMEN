"""The public part of the OpenAPI document must stay compatible with contracts/openapi-v1.json.

Only the public surface is compared: /api/v1/*, /health, /ready and
/openapi.json (the paths that docs/README.md documents). The committed file
holds the whole document; the internal UI paths in it are not checked.

For those paths the test fails when a path, a method, a required parameter or
a response code disappears or changes type; when a field of a request body or
of a response (one level deep) disappears or changes type; when a response
field stops being required; or when a request gains a required parameter,
body or body field. Additions pass.

Refreshing the snapshot accepts every change in it, compatible or not:

    cd backend
    INLUMEN_UPDATE_OPENAPI_SNAPSHOT=1 python -m pytest tests/test_openapi_compatibility.py

An incompatible change of /api/v1 breaks clients and needs a decision (a new
path or a new major API version), not a refresh.
"""
import copy
import json
import os
from pathlib import Path

from public_api import build_openapi_schema

SNAPSHOT = Path(__file__).resolve().parents[2] / "contracts" / "openapi-v1.json"
METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
PUBLIC_PATHS = ("/health", "/ready", "/openapi.json")
REFRESH = (
    "Within 1.x, clients of /api/v1 must keep working: add a new path, parameter or field "
    "and keep the old one. An incompatible change of /api/v1 needs a decision by the "
    "maintainers (a new path or a new major API version), not a snapshot refresh. "
    "Refreshing the snapshot (`cd backend && INLUMEN_UPDATE_OPENAPI_SNAPSHOT=1 python -m pytest "
    "tests/test_openapi_compatibility.py`) accepts every change listed above; do it only "
    "after that decision, and record the break in the release notes."
)


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path == "/api/v1" or path.startswith("/api/v1/")


def _resolve(document, item):
    """Follow a local $ref (#/components/...) until a plain object is reached."""
    seen = set()
    while isinstance(item, dict) and "$ref" in item:
        reference = item["$ref"]
        if reference in seen or not reference.startswith("#/"):
            break
        seen.add(reference)
        item = document
        for part in reference[2:].split("/"):
            item = item.get(part, {}) if isinstance(item, dict) else {}
    return item if isinstance(item, dict) else {}


def _schema_type(document, schema):
    schema = _resolve(document, schema)
    if "type" in schema:
        return schema["type"]
    for combiner in ("oneOf", "anyOf", "allOf"):
        if combiner in schema:
            return combiner + ":" + ",".join(sorted(str(_schema_type(document, part)) for part in schema[combiner]))
    return None


def _shape(document, schema):
    """Type, field types and required fields of a schema, one level deep."""
    schema = _resolve(document, schema)
    properties, required = {}, set(schema.get("required") or [])
    for part in [schema] + [_resolve(document, item) for item in schema.get("allOf") or []]:
        for name, field in (part.get("properties") or {}).items():
            properties[name] = _schema_type(document, field)
        required |= set(part.get("required") or [])
    return _schema_type(document, schema), properties, required


def _content(document, raw):
    content = _resolve(document, raw).get("content") or {}
    return {media: _shape(document, (body or {}).get("schema")) for media, body in content.items()}


def _parameters(document, path_item, operation):
    """Parameters by (name, in); operation entries override path entries."""
    parameters = {}
    for raw in list(path_item.get("parameters") or []) + list(operation.get("parameters") or []):
        parameter = _resolve(document, raw)
        if parameter.get("name"):
            parameters[(parameter["name"], parameter.get("in"))] = parameter
    return parameters


def compatibility_problems(old, new):
    """Plain-language list of what clients of ``old`` would lose in ``new``."""
    problems = []
    new_paths = new.get("paths") or {}
    for path, old_item in (old.get("paths") or {}).items():
        if not is_public(path):
            continue
        new_item = new_paths.get(path)
        if new_item is None:
            problems.append(f"path {path} was removed")
            continue
        for method in METHODS:
            if method not in old_item:
                continue
            where = f"{method.upper()} {path}"
            if method not in new_item:
                problems.append(f"{where} was removed")
                continue
            old_operation, new_operation = old_item[method], new_item[method]
            old_parameters = _parameters(old, old_item, old_operation)
            new_parameters = _parameters(new, new_item, new_operation)
            for key, parameter in old_parameters.items():
                name = f"{key[1]} parameter {key[0]}"
                if not parameter.get("required"):
                    continue
                current = new_parameters.get(key)
                if current is None:
                    problems.append(f"{where}: required {name} was removed")
                    continue
                before = _schema_type(old, parameter.get("schema"))
                after = _schema_type(new, current.get("schema"))
                if before != after:
                    problems.append(f"{where}: {name} changed type from {before} to {after}")
            for key, parameter in new_parameters.items():
                if parameter.get("required") and not (old_parameters.get(key) or {}).get("required"):
                    problems.append(f"{where}: {key[1]} parameter {key[0]} is now required")
            old_body = _resolve(old, old_operation.get("requestBody"))
            new_body = _resolve(new, new_operation.get("requestBody"))
            if new_body.get("required") and not old_body.get("required"):
                problems.append(f"{where}: the request body is now required")
            new_request = _content(new, new_body)
            for media, (kind, fields, required) in _content(old, old_body).items():
                label = f"{where}: request body ({media})"
                if media not in new_request:
                    problems.append(f"{label} is no longer accepted")
                    continue
                new_kind, new_fields, new_required = new_request[media]
                if new_kind != kind:
                    problems.append(f"{label} changed type from {kind} to {new_kind}")
                for name, field_type in fields.items():
                    if name not in new_fields:
                        problems.append(f"{label}: field {name} was removed")
                    elif new_fields[name] != field_type:
                        problems.append(f"{label}: field {name} changed type from {field_type} to {new_fields[name]}")
                for name in sorted(new_required - required):
                    problems.append(f"{label}: field {name} is now required")
            new_responses = new_operation.get("responses") or {}
            for code, raw in (old_operation.get("responses") or {}).items():
                if code not in new_responses:
                    problems.append(f"{where}: response {code} was removed")
                    continue
                after = _content(new, new_responses[code])
                for media, (kind, fields, required) in _content(old, raw).items():
                    label = f"{where}: response {code} ({media})"
                    if media not in after:
                        problems.append(f"{where}: response {code} no longer returns {media}")
                        continue
                    new_kind, new_fields, new_required = after[media]
                    if new_kind != kind:
                        problems.append(f"{label} changed type from {kind} to {new_kind}")
                    for name, field_type in fields.items():
                        if name not in new_fields:
                            problems.append(f"{label}: field {name} was removed")
                        elif new_fields[name] != field_type:
                            problems.append(f"{label}: field {name} changed type from {field_type} to {new_fields[name]}")
                    for name in sorted(required - new_required):
                        problems.append(f"{label}: field {name} is no longer required")
    return problems


def test_the_public_api_keeps_every_published_path_parameter_and_response():
    current = build_openapi_schema()
    if os.getenv("INLUMEN_UPDATE_OPENAPI_SNAPSHOT") == "1":
        SNAPSHOT.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    problems = compatibility_problems(snapshot, current)
    assert not problems, (
        "The public API is no longer compatible with contracts/openapi-v1.json:\n- "
        + "\n- ".join(problems) + "\n" + REFRESH
    )


def test_the_snapshot_describes_api_v1():
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert snapshot["openapi"].startswith("3.")
    assert any(path.startswith("/api/v1/") for path in snapshot["paths"])


# The comparison itself, on small documents.

def _document(**operation_changes):
    operation = {
        "parameters": [
            {"$ref": "#/components/parameters/Id"},
            {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}},
        ],
        "responses": {
            "200": {"description": "ok", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Item"}}}},
            "404": {"$ref": "#/components/responses/NotFound"},
        },
    }
    operation.update(operation_changes)
    return {
        "openapi": "3.0.3",
        "paths": {"/api/v1/items/{id}": {"get": operation}},
        "components": {
            "parameters": {"Id": {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}},
            "responses": {"NotFound": {"description": "missing", "content": {"application/json": {"schema": {"type": "object"}}}}},
            "schemas": {"Item": {"type": "object"}},
        },
    }


def test_additions_are_compatible():
    old = _document()
    new = _document()
    new["paths"]["/api/v1/other"] = {"get": {"responses": {"200": {"description": "ok"}}}}
    new["paths"]["/api/v1/items/{id}"]["post"] = {"responses": {"201": {"description": "made"}}}
    operation = new["paths"]["/api/v1/items/{id}"]["get"]
    operation["parameters"].append({"name": "sort", "in": "query", "required": False, "schema": {"type": "string"}})
    operation["responses"]["409"] = {"description": "conflict"}
    operation["requestBody"] = {"required": False, "content": {}}
    assert compatibility_problems(old, new) == []


def test_removals_and_type_changes_are_reported():
    old = _document()
    assert compatibility_problems(old, {"paths": {}}) == ["path /api/v1/items/{id} was removed"]
    assert compatibility_problems(old, {"paths": {"/api/v1/items/{id}": {"post": {}}}}) == ["GET /api/v1/items/{id} was removed"]

    no_id = _document(parameters=[])
    assert compatibility_problems(old, no_id) == ["GET /api/v1/items/{id}: required path parameter id was removed"]

    retyped = _document()
    retyped["components"]["parameters"]["Id"]["schema"] = {"type": "integer"}
    retyped["components"]["schemas"]["Item"] = {"type": "array"}
    assert compatibility_problems(old, retyped) == [
        "GET /api/v1/items/{id}: path parameter id changed type from string to integer",
        "GET /api/v1/items/{id}: response 200 (application/json) changed type from object to array",
    ]

    fewer_codes = _document(responses={"200": old["paths"]["/api/v1/items/{id}"]["get"]["responses"]["200"]})
    assert compatibility_problems(old, fewer_codes) == ["GET /api/v1/items/{id}: response 404 was removed"]

    stricter = _document(requestBody={"required": True, "content": {}})
    stricter["paths"]["/api/v1/items/{id}"]["get"]["parameters"][1]["required"] = True
    assert compatibility_problems(old, stricter) == [
        "GET /api/v1/items/{id}: query parameter limit is now required",
        "GET /api/v1/items/{id}: the request body is now required",
    ]


# The comparison on modified copies of the committed document.

def _snapshot_copy():
    return copy.deepcopy(json.loads(SNAPSHOT.read_text(encoding="utf-8")))


def _body_schema(document, path, method, code=None):
    """The resolved JSON schema object inside ``document`` (edits change the document)."""
    operation = document["paths"][path][method]
    holder = operation["requestBody"] if code is None else operation["responses"][code]
    media = _resolve(document, holder)["content"]["application/json"]
    return _resolve(document, media["schema"])


def test_the_snapshot_is_compatible_with_itself():
    assert compatibility_problems(_snapshot_copy(), _snapshot_copy()) == []


def test_internal_paths_are_not_compared_but_public_ones_are():
    old, new = _snapshot_copy(), _snapshot_copy()
    internal = [path for path in old["paths"] if not is_public(path)]
    assert internal and {"/health", "/ready", "/openapi.json"} <= set(old["paths"])
    for path in internal:
        del new["paths"][path]
    assert compatibility_problems(old, new) == []
    del new["paths"]["/ready"]
    assert compatibility_problems(old, new) == ["path /ready was removed"]


def test_a_removed_or_renamed_response_field_fails():
    old, new = _snapshot_copy(), _snapshot_copy()
    schema = _body_schema(new, "/api/v1/pipelines", "get", "200")
    schema["properties"]["items"] = schema["properties"].pop("pipelines")
    schema["required"] = ["items"]
    problems = compatibility_problems(old, new)
    assert "GET /api/v1/pipelines: response 200 (application/json): field pipelines was removed" in problems
    assert "GET /api/v1/pipelines: response 200 (application/json): field pipelines is no longer required" in problems


def test_a_changed_response_field_type_fails():
    old, new = _snapshot_copy(), _snapshot_copy()
    _body_schema(new, "/health", "get", "200")["properties"]["status"] = {"type": "integer"}
    assert compatibility_problems(old, new) == [
        "GET /health: response 200 (application/json): field status changed type from string to integer",
    ]


def test_a_newly_required_or_removed_request_field_fails():
    old, new = _snapshot_copy(), _snapshot_copy()
    schema = _body_schema(new, "/api/v1/pipelines", "post")
    schema["required"] = list(schema.get("required") or []) + ["description"]
    del schema["properties"]["label"]
    assert compatibility_problems(old, new) == [
        "POST /api/v1/pipelines: request body (application/json): field label was removed",
        "POST /api/v1/pipelines: request body (application/json): field description is now required",
    ]


def test_added_optional_fields_pass():
    old, new = _snapshot_copy(), _snapshot_copy()
    _body_schema(new, "/api/v1/pipelines", "post")["properties"]["tags"] = {"type": "array"}
    _body_schema(new, "/api/v1/pipelines", "get", "200")["properties"]["next_page"] = {"type": "string"}
    assert compatibility_problems(old, new) == []
