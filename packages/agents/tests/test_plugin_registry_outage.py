"""A plugin registry outage gives a fixed validation warning (CodeQL py/stack-trace-exposure).

The validation report reaches the user and the design agent, so the text of
the registry exception (which can name the registry database) must not be in it.
"""

import logging

from inlumen.contracts.pipeline_graph_validation import validate_pipeline_graph
from inlumen.contracts.plugins import CallablePluginSource, use_plugin_source

SECRET_TEXT = "connection to registry-db:5432 failed for user plugin-admin"
REGISTRY_URL = "postgresql://plugin-admin:registry-password@registry-db:5432/plugins"


def _failing_get(_plugin_id):
    raise RuntimeError(f"{SECRET_TEXT} ({REGISTRY_URL})")


def test_registry_outage_warning_has_no_exception_text(caplog):
    graph = {
        "nodes": [{
            "id": "n1",
            "data": {"type": "task", "label": "Anonymize", "template_label": "plugin:text-anonymizer"},
        }],
        "edges": [],
    }
    source = CallablePluginSource(get=_failing_get, manifests=lambda: [])
    with use_plugin_source(source), caplog.at_level(logging.WARNING):
        report = validate_pipeline_graph(graph)

    issues = [issue for issue in report["issues"] if issue["code"] == "plugin-registry-unavailable"]
    assert issues == [{
        "severity": "warning",
        "category": "configuration",
        "code": "plugin-registry-unavailable",
        "message": "Plugin registry is unavailable.",
        "node_id": "n1",
    }]
    assert SECRET_TEXT not in str(report)
    assert SECRET_TEXT in caplog.text
    assert "RuntimeError" in caplog.text and "_failing_get" in caplog.text
    assert "registry-password" not in caplog.text
    assert "postgresql://***:***@registry-db:5432/plugins" in caplog.text
