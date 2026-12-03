import builtins
import contextlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from inlumen.contracts import artifact_runtime
from inlumen.contracts.artifact_runtime import ArtifactContractError, schema_errors, validate_artifact

SCHEMA = {
    "type": "object",
    "required": ["n_clusters", "labels"],
    "additionalProperties": False,
    "properties": {
        "n_clusters": {"type": "integer", "minimum": 1},
        "score": {"type": ["number", "null"]},
        "method": {"enum": ["kmeans", "dbscan"]},
        "labels": {"type": "array", "minItems": 1, "items": {"type": "string"}},
    },
}
VALID = {"n_clusters": 3, "score": 0.42, "method": "kmeans", "labels": ["a", "b"]}
INVALID = [
    {"labels": ["a"]},  # n_clusters missing
    {"n_clusters": 0, "labels": ["a"]},  # below the minimum
    {"n_clusters": 2.5, "labels": ["a"]},  # not an integer
    {"n_clusters": True, "labels": ["a"]},  # a boolean is not a number
    {"n_clusters": 2, "labels": []},  # too few items
    {"n_clusters": 2, "labels": [1]},  # item of the wrong type
    {"n_clusters": 2, "labels": ["a"], "method": "pca"},  # not in the enum
    {"n_clusters": 2, "labels": ["a"], "extra": 1},  # additional property
]


def without_jsonschema():
    real_import = builtins.__import__

    def refuse(name, *args, **kwargs):
        if name == "jsonschema" or name.startswith("jsonschema."):
            raise ImportError("No module named 'jsonschema'")
        return real_import(name, *args, **kwargs)

    real_find_spec = importlib.util.find_spec

    def no_spec(name, *args, **kwargs):
        if name == "jsonschema" or name.startswith("jsonschema."):
            return None
        return real_find_spec(name, *args, **kwargs)

    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(builtins, "__import__", refuse))
    stack.enter_context(mock.patch.object(importlib.util, "find_spec", no_spec))
    return stack


class SchemaCheckWithoutJsonschemaTest(unittest.TestCase):
    def test_the_fallback_agrees_with_jsonschema_on_common_keywords(self):
        for value in [VALID, *INVALID]:
            with self.subTest(value=value):
                expected = bool(schema_errors(SCHEMA, value))
                with without_jsonschema():
                    self.assertEqual(expected, bool(schema_errors(SCHEMA, value)))
        self.assertEqual([], schema_errors(SCHEMA, VALID))

    def test_a_json_output_is_checked_when_jsonschema_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp, without_jsonschema():
            path = Path(tmp) / "report.json"
            declaration = {"name": "report", "filename": "report.json", "kind": "json",
                           "format": "json", "schema": SCHEMA}
            path.write_text(json.dumps(VALID))
            self.assertEqual(str(path.resolve()), validate_artifact(tmp, declaration)["path"])
            path.write_text(json.dumps({"labels": ["a"]}))
            with self.assertRaisesRegex(ArtifactContractError, "'n_clusters' is a required property"):
                validate_artifact(tmp, declaration)

    def test_the_embedded_runtime_source_carries_the_fallback(self):
        from inlumen.contracts import artifact_runtime_source

        source = artifact_runtime_source()
        self.assertIn("def _basic_schema_errors", source)
        self.assertNotIn("\n            from jsonschema import", source.split("def schema_errors")[0])
        self.assertTrue(callable(artifact_runtime._basic_schema_errors))


if __name__ == "__main__":
    unittest.main()
