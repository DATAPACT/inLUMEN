"""The frozen Project JSON documents against the published schema.

The fixtures live next to the frontend tests that import and export them
(frontend/src/features/flow/__fixtures__). Do not regenerate them to make a
test pass: a document saved by 1.0.0 must stay valid in 1.x.
"""
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from inlumen.contracts.project_ir import PROJECT_IR_SCHEMA_VERSION, project_document

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCHEMA = REPOSITORY_ROOT / "contracts" / "v2" / "project.schema.json"
FIXTURES = REPOSITORY_ROOT / "frontend" / "src" / "features" / "flow" / "__fixtures__"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _validator() -> Draft202012Validator:
    schema = _load(SCHEMA)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _errors(document) -> list[str]:
    return [f"{list(error.path)}: {error.message}" for error in _validator().iter_errors(document)]


def test_frozen_v2_document_matches_the_schema():
    document = _load(FIXTURES / "project-v2.json")
    assert document["schema_version"] == PROJECT_IR_SCHEMA_VERSION
    assert _errors(document) == []


def test_frozen_v2_document_covers_every_node_kind():
    document = _load(FIXTURES / "project-v2.json")
    kinds = {node["kind"] for node in document["pipeline"]["nodes"]}
    assert kinds == set(_load(SCHEMA)["$defs"]["node"]["properties"]["kind"]["enum"])


def test_legacy_document_is_not_a_v2_document():
    """Unversioned files are migrated by the importer, not validated by the schema."""
    assert _errors(_load(FIXTURES / "project-legacy.json"))


def test_python_writer_output_matches_the_schema():
    legacy = _load(FIXTURES / "project-legacy.json")
    assert _errors(project_document(legacy, name="Legacy")) == []
