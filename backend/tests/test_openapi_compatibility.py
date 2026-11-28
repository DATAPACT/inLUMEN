"""The public OpenAPI document must stay compatible with contracts/openapi-v1.json.

The test fails when a path, a method, a required parameter or a response code
of the committed snapshot disappears or changes type, or when an existing
operation gains a required parameter or a required body. Additions pass.

To refresh the snapshot after an intended change (and to record additions):

    cd backend
    INLUMEN_UPDATE_OPENAPI_SNAPSHOT=1 python -m pytest tests/test_openapi_compatibility.py

A removal or a type change breaks clients of /api/v1: within 1.x, add a new
path or parameter instead, and keep the old one.
"""
import json
import os
from pathlib import Path

from public_api import build_openapi_schema

SNAPSHOT = Path(__file__).resolve().parents[2] / "contracts" / "openapi-v1.json"
METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
REFRESH = (
    "If the change is intended, refresh the snapshot with "
    "`cd backend && INLUMEN_UPDATE_OPENAPI_SNAPSHOT=1 python -m pytest tests/test_openapi_compatibility.py` "
    "and explain the break in the release notes."
)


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


def _parameters(document, path_item, operation):
    """Parameters by (name, in); operation entries override path entries."""
    parameters = {}
    for raw in list(path_item.get("parameters") or []) + list(operation.get("parameters") or []):
        parameter = _resolve(document, raw)
        if parameter.get("name"):
            parameters[(parameter["name"], parameter.get("in"))] = parameter
    return parameters


def _response(document, raw):
    response = _resolve(document, raw)
    content = response.get("content") or {}
    return {media: _schema_type(document, (body or {}).get("schema")) for media, body in content.items()}


def compatibility_problems(old, new):
    """Plain-language list of what clients of ``old`` would lose in ``new``."""
    problems = []
    new_paths = new.get("paths") or {}
    for path, old_item in (old.get("paths") or {}).items():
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
            new_responses = new_operation.get("responses") or {}
            for code, raw in (old_operation.get("responses") or {}).items():
                if code not in new_responses:
                    problems.append(f"{where}: response {code} was removed")
                    continue
                before, after = _response(old, raw), _response(new, new_responses[code])
                for media, kind in before.items():
                    if media not in after:
                        problems.append(f"{where}: response {code} no longer returns {media}")
                    elif after[media] != kind:
                        problems.append(f"{where}: response {code} ({media}) changed type from {kind} to {after[media]}")
    return problems


def test_the_public_api_keeps_every_published_path_parameter_and_response():
    current = build_openapi_schema()
    if os.getenv("INLUMEN_UPDATE_OPENAPI_SNAPSHOT") == "1":
        SNAPSHOT.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    problems = compatibility_problems(snapshot, current)
    assert not problems, (
        "The OpenAPI document is no longer compatible with contracts/openapi-v1.json:\n- "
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
