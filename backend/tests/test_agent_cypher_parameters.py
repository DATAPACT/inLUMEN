"""Values from agent tool arguments reach Neo4j as query parameters, never as Cypher text.

The unit tests call every query method of pipeline_agent.neo4j_store with
hostile values and check that none of them appears in the query text. The
integration test (RUN_NEO4J_INTEGRATION=1, disposable database only) writes
hostile values through the real store and checks that they are stored as
plain text and that nothing else changed.
"""
import asyncio
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graph.neo4j_api import _query_parameters, _validate_workspace_cypher  # noqa: E402
from inlumen.design.store import (  # noqa: E402
    FlowConfiguration,
    NewStep,
    Predecessor,
    SubpipelineBinding,
    SubpipelineConfiguration,
)
from pipeline_agent.neo4j_store import Neo4jGraphStore  # noqa: E402

# Quotes, a backslash, a backtick, a closing brace, a comment, newlines and a
# second statement: each would change the query if it were put into the text.
HOSTILE = [
    "x' }) MATCH (n) DETACH DELETE n //",
    'x" }) MATCH (n) DETACH DELETE n //',
    "x\\' OR 1=1 //",
    "`STEP` }) DETACH DELETE n",
    "a\nMATCH (n) DETACH DELETE n\n//",
    "x'; MATCH (n) DETACH DELETE n; RETURN '",
    "}]} RETURN 1 UNION MATCH (n) RETURN n //",
]
MARKER = "DETACH DELETE n"


def _holds(data, value: str) -> bool:
    """True when ``value`` is contained in a string anywhere in ``data`` (keys included)."""
    if isinstance(data, str):
        return value in data
    if isinstance(data, dict):
        return any(_holds(key, value) or _holds(item, value) for key, item in data.items())
    if isinstance(data, list):
        return any(_holds(item, value) for item in data)
    return False


def _calls(store_call):
    """Run one store call against a fake run_neo4j_query; return (query, parameters) pairs."""
    captured = []

    async def run_query(query, query_type, **kwargs):
        captured.append((query, kwargs.get("parameters") or {}))
        return "[]"

    with patch("pipeline_agent.neo4j_store.run_neo4j_query", side_effect=run_query):
        asyncio.run(store_call(Neo4jGraphStore()))
    return captured


def _step(value: str, *, subpipeline: bool = False) -> NewStep:
    binding = SubpipelineBinding(
        reference={"pipeline_uid": value, "pipeline_name": value, "version_uid": value, "version_name": value},
        input_ids=[value],
        output_ids=[value],
    ) if subpipeline else None
    return NewStep(
        step_type="subpipeline" if subpipeline else "task",
        props={"type": "task", "label": value, "description": value, "definition_version": 1,
               value.replace("\n", " "): value},
        subpipeline=binding,
    )


def _store_calls(value: str):
    """Every query method of the store, called with ``value`` in every text argument."""
    return [
        lambda store: store.find_predecessor(value),
        lambda store: store.connection_context(value, value),
        lambda store: store.find_reusable_pipeline_by_name(value),
        lambda store: store.find_reusable_pipelines(
            pipeline_uid=value, pipeline_name=value, version_uid=value, version_name=value),
        lambda store: store.find_reusable_pipelines(
            pipeline_uid="", pipeline_name=value, version_uid="", version_name=value),
        lambda store: store.get_reusable_pipeline(value, value),
        lambda store: store.inspect_subpipeline_step(value),
        lambda store: store.upsert_pipeline(value, value, value),
        lambda store: store.create_step(_step(value), target_port=value),
        lambda store: store.create_step(_step(value, subpipeline=True), target_port=value),
        lambda store: store.create_step(NewStep("source", {"label": value}), target_port=value),
        lambda store: store.create_step(
            _step(value), target_port=value,
            predecessor=Predecessor(pipeline_uid=value, flow_id=value, source_port=value)),
        lambda store: store.connect_steps(value, value, value, value, False),
        lambda store: store.disconnect_steps(value, value, value, value),
        lambda store: store.configure_flow_step(FlowConfiguration(
            flow_id=value, behavior=value, parameters={value: value}, ports_json=value,
            input_port=value, default_output_port=value)),
        lambda store: store.create_reusable_pipeline(
            value, value, {"nodes": [{"label": value}], "edges": []}, {value: value}, {value: value}),
        lambda store: store.configure_subpipeline_step(SubpipelineConfiguration(
            flow_id=value, pipeline_uid=value, version_uid=value, definition_json=value,
            ports_json=value, input_ids=[value], output_ids=[value],
            input_mapping={value: value}, output_mapping={value: value})),
        lambda store: store.insert_step(
            _step(value), before_flow_id=value, after_flow_id=None,
            new_input_port=value, new_output_port=value),
        lambda store: store.insert_step(
            _step(value), before_flow_id=value, after_flow_id=value,
            new_input_port=value, new_output_port=value),
        lambda store: store.delete_step(value),
    ]


class HostileValuesStayOutOfCypherTests(unittest.TestCase):
    def test_no_hostile_value_appears_in_any_query_text(self):
        for value in HOSTILE:
            for index, call in enumerate(_store_calls(value)):
                with self.subTest(value=value, call=index):
                    calls = _calls(call)
                    self.assertTrue(calls)
                    for query, parameters in calls:
                        self.assertNotIn(MARKER, query)
                        self.assertNotIn(value, query)
                        _validate_workspace_cypher(query)
                        self.assertTrue(_holds(parameters, value), parameters)

    def test_queries_without_values_are_unchanged_and_take_no_parameters(self):
        for call in (lambda store: store.overview(), lambda store: store.list_reusable_pipelines(),
                     lambda store: store.delete_all_steps()):
            for query, parameters in _calls(call):
                self.assertEqual({}, parameters)
                self.assertIsNone(re.search(r"\$[A-Za-z_]", query))

    def test_query_route_accepts_only_plain_parameter_objects(self):
        self.assertEqual({}, _query_parameters(None))
        self.assertEqual({"name": "x' //"}, _query_parameters({"name": "x' //"}))
        for bad in ([1], "name", {"bad name": 1}, {"inlumen_literal_0": "x"}, {1: "x"}, {"a`b": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _query_parameters(bad)


@unittest.skipUnless(os.getenv("RUN_NEO4J_INTEGRATION") == "1", "requires disposable Neo4j")
class HostileValuesOnNeo4jTests(unittest.TestCase):
    """Writes through the real query route; deletes all data of the database."""

    def _session(self):
        from graph.neo4j_api import _base_driver

        return _base_driver.session()

    def test_hostile_values_are_stored_as_text_and_change_nothing_else(self):
        with patch.dict("os.environ", {"AUTH_ENABLED": "false"}):
            with self._session() as session:
                session.run("MATCH (n) DETACH DELETE n").consume()
                session.run("CREATE (:KEEP_ME {name: 'marker'})").consume()

            async def write():
                store = Neo4jGraphStore()
                await store.upsert_pipeline(HOSTILE[0], HOSTILE[4], "")
                for value in HOSTILE:
                    rows = await store.create_step(
                        NewStep("source", {"type": "source", "label": value, "description": value}),
                        target_port="")
                    self.assertTrue(rows, value)
                return await store.find_reusable_pipeline_by_name(HOSTILE[5])

            self.assertEqual([], json.loads(asyncio.run(write())))
            with self._session() as session:
                labels = {row["label"] for row in session.run("MATCH (s:STEP) RETURN s.label AS label")}
                pipeline = session.run("MATCH (p:PIPELINE) RETURN p.name AS name, p.description AS d").single()
                kept = session.run("MATCH (n:KEEP_ME) RETURN count(n) AS count").single()["count"]
                session.run("MATCH (n) DETACH DELETE n").consume()
        self.assertEqual(set(HOSTILE), labels)
        self.assertEqual((HOSTILE[0], HOSTILE[4]), (pipeline["name"], pipeline["d"]))
        self.assertEqual(1, kept)


if __name__ == "__main__":
    unittest.main()
