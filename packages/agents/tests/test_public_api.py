"""The public API of inlumen-agents: the declared names and the entry-point signatures.

The Stability section of the README says what is public. These tests fail when
a public name is added or removed, when a documented entry point changes in a
way that breaks existing callers, or when the GraphStore protocol changes at
all, so that such a change is made on purpose. A new optional parameter of an
entry point passes; record it in CHANGELOG.md and in SIGNATURES. Update the
expected values here only together with an entry in CHANGELOG.md.
"""

from __future__ import annotations

import importlib
import inspect
import json
import subprocess
import sys
import warnings

import pytest

CHANGE_RULE = (
    "The public API of inlumen-agents changed. Record the change in "
    "packages/agents/CHANGELOG.md and update this test. A removal, a rename or an "
    "incompatible signature change needs a new major version (see the Stability "
    "section of packages/agents/README.md)."
)

# The extras each module needs: imported only when the extra is installed.
DESIGN = "design"
CODEGEN = "codegen"

# module -> (extra or None, the names in its __all__)
PUBLIC_NAMES: dict[str, tuple[str | None, list[str]]] = {
    "inlumen": (None, []),
    "inlumen.contracts": (None, ["artifact_runtime_source", "package_version"]),
    "inlumen.contracts.artifact_runtime": (None, [
        "ArtifactContractError", "CONTRACT_ID", "assign_output_ports",
        "prepare_node_environment", "publish_port_artifacts", "stage_bound_artifacts",
        "validate_connection_contract", "validate_declaration", "validate_result",
    ]),
    "inlumen.contracts.map_scope": (None, ["MapScope", "is_collect", "is_map", "map_scopes"]),
    "inlumen.contracts.node_definitions": (None, [
        "NodeDefinition", "NodeDefinitionRegistry", "NodeDefinitionValidationError",
        "get_node_definition_registry",
    ]),
    "inlumen.contracts.node_ports": (None, ["normalize_node_ports", "ports_for_template", "ports_json"]),
    "inlumen.contracts.pipeline_graph_validation": (None, [
        "FLOW_BEHAVIORS", "FLOW_EXPRESSION_PATTERN", "validate_pipeline_graph",
        "validation_issue_messages",
    ]),
    "inlumen.contracts.plugin_manifest": (None, [
        "DEFAULT_OUTPUT_MODE", "OUTPUT_MODES", "OUTPUT_MODE_ENRICH", "PLUGIN_TEMPLATE_PREFIX",
        "PluginManifestError", "default_parameters", "is_plugin_template",
        "parameters_for_operation", "plugin_id_from_template", "plugin_ports", "plugin_summary",
        "plugin_template", "required_parameter_names", "resolve_operation",
        "secret_parameter_names", "supports_enrich", "validate_plugin_manifest",
    ]),
    "inlumen.contracts.plugins": (None, [
        "CallablePluginSource", "PLUGIN_TEMPLATE_PREFIX", "PluginManifestError",
        "PluginNotInstalled", "PluginSource", "StaticPluginSource", "installed_plugin_manifest",
        "installed_plugin_manifests", "is_plugin_template", "plugin_id_from_template",
        "plugin_manifest_for_template", "plugin_ports", "plugin_summary", "plugin_template",
        "required_parameter_names", "secret_parameter_names", "set_plugin_source",
        "use_plugin_source", "validate_plugin_manifest", "with_plugin_secret_keys",
    ]),
    "inlumen.contracts.port_types": (None, [
        "FILES_AS_SEPARATE", "file_port_ids", "files_as", "kind_for_filename",
    ]),
    "inlumen.contracts.project_ir": (None, ["PROJECT_IR_SCHEMA_VERSION", "project_document"]),
    "inlumen.contracts.step_types": (None, ["normalize_step_type"]),
    "inlumen.contracts.subpipeline_reference": (None, [
        "derive_subpipeline_interface", "hydrate_reusable_file_references",
        "normalize_reusable_pipeline_graph", "plan_subpipeline_port_migration",
        "public_ports_for_interface", "reusable_pipeline_nesting_error",
    ]),
    "inlumen.contracts.task_package_contract": (None, [
        "AUTHORING_GUIDE", "EXAMPLE", "TASK_METADATA_FILENAME", "TASK_SCHEMA",
        "parse_task_metadata", "public_manifest", "resolve_requirements",
        "task_data_contract", "validate_package",
    ]),
    "inlumen.design": (None, []),
    "inlumen.design.catalog": (DESIGN, ["Catalog"]),
    "inlumen.design.memory_store": (DESIGN, ["InMemoryGraphStore"]),
    "inlumen.design.run": (DESIGN, ["DesignResult", "design", "openai_model_client"]),
    "inlumen.design.store": (DESIGN, [
        "FlowConfiguration", "GraphStore", "NewStep", "Predecessor", "Rows",
        "SubpipelineBinding", "SubpipelineConfiguration",
    ]),
    "inlumen.design.store_contract": (DESIGN, ["SCENARIOS", "observe"]),
    "inlumen.design.team": (DESIGN, ["build_design_team"]),
    "inlumen.design.turn": (DESIGN, ["DesignTurn", "run_design_turn"]),
    "inlumen.codegen": (None, []),
    "inlumen.codegen.model": (CODEGEN, ["ModelClient", "ModelReply"]),
    "inlumen.codegen.run": (CODEGEN, [
        "CodegenResult", "DockerSandbox", "ModelClient", "NoSandbox", "generate", "http_model",
    ]),
    "inlumen.codegen.sandbox": (CODEGEN, [
        "DockerSandbox", "NoSandbox", "Sandbox", "cancel_sandbox_run",
    ]),
}

P, K, V = "POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY", "VAR_KEYWORD"
NO_DEFAULT = None

# "module:qualified name" -> [(parameter, kind, repr of the default)].
# Parameters whose names start with an underscore are not public and not pinned.
SIGNATURES: dict[str, list[tuple[str, str, str | None]]] = {
    "inlumen.contracts:artifact_runtime_source": [],
    "inlumen.contracts:package_version": [],
    "inlumen.contracts.node_definitions:get_node_definition_registry": [],
    "inlumen.contracts.pipeline_graph_validation:validate_pipeline_graph": [
        ("graph", P, NO_DEFAULT),
    ],
    "inlumen.contracts.project_ir:project_document": [
        ("graph", P, NO_DEFAULT), ("name", K, "''"), ("description", K, "''"),
    ],
    "inlumen.contracts.task_package_contract:validate_package": [("files", P, NO_DEFAULT)],
    "inlumen.design.run:design": [
        ("request", P, NO_DEFAULT), ("model", K, NO_DEFAULT), ("catalog", K, "None"),
        ("graph", K, "None"), ("name", K, "''"), ("events", K, "None"),
        ("max_tool_iterations", K, "30"),
    ],
    "inlumen.design.run:openai_model_client": [
        ("model", P, NO_DEFAULT), ("base_url", K, "None"), ("api_key", K, "None"),
        ("model_info", K, "None"), ("kwargs", V, NO_DEFAULT),
    ],
    "inlumen.design.run:DesignResult": [
        ("message", P, NO_DEFAULT), ("graph", P, NO_DEFAULT), ("project", P, NO_DEFAULT),
        ("sync", P, NO_DEFAULT), ("accepted", P, NO_DEFAULT), ("repaired", P, NO_DEFAULT),
        ("requests", P, "<factory>"), ("package_version", P, "''"),
        ("catalog_fingerprint", P, "''"),
    ],
    "inlumen.design.memory_store:InMemoryGraphStore": [
        ("graph", P, "None"), ("reusable_pipelines", K, "()"),
    ],
    "inlumen.design.catalog:Catalog": [
        ("node_definitions", P, "<factory>"), ("plugins", P, "()"),
        ("reusable_pipelines", P, "()"),
    ],
    "inlumen.design.catalog:Catalog.default": [],
    "inlumen.design.catalog:Catalog.fingerprint": [("self", P, NO_DEFAULT)],
    "inlumen.design.team:build_design_team": [
        ("model_client", P, NO_DEFAULT), ("store", P, NO_DEFAULT), ("preview_mode", K, "False"),
        ("node_definitions", K, "None"), ("max_tool_iterations", K, "30"),
    ],
    "inlumen.design.turn:run_design_turn": [
        ("user_message", K, NO_DEFAULT), ("team", K, NO_DEFAULT), ("graph", K, NO_DEFAULT),
        ("canvas_graph", K, NO_DEFAULT), ("agent_graph", K, NO_DEFAULT),
        ("visible_before_graph", K, NO_DEFAULT), ("restore_read_only_changes", K, "True"),
    ],
    "inlumen.design.turn:DesignTurn": [
        ("assistant_message", P, NO_DEFAULT), ("graph", P, NO_DEFAULT), ("sync", P, NO_DEFAULT),
        ("repaired", P, "False"),
    ],
    "inlumen.design.store_contract:observe": [("store", P, NO_DEFAULT), ("name", P, NO_DEFAULT)],
    "inlumen.codegen.run:generate": [
        ("graph", P, NO_DEFAULT), ("model", K, NO_DEFAULT), ("sandbox", K, "None"),
        ("files", K, "None"), ("instruction", K, "''"), ("runtime", K, "None"),
        ("options", K, "None"), ("events", K, "None"), ("progress", K, "None"),
    ],
    "inlumen.codegen.run:http_model": [
        ("model", P, NO_DEFAULT), ("base_url", K, NO_DEFAULT), ("api_key", K, NO_DEFAULT),
        ("provider", K, "'openai'"), ("config", V, NO_DEFAULT),
    ],
    "inlumen.codegen.run:CodegenResult": [
        ("response", P, NO_DEFAULT), ("requests", P, "<factory>"), ("package_version", P, "''"),
    ],
    "inlumen.codegen.run:CodegenResult.write_packages": [
        ("self", P, NO_DEFAULT), ("directory", P, NO_DEFAULT),
    ],
    "inlumen.codegen.model:ModelReply": [
        ("content", P, NO_DEFAULT), ("usage", P, "None"), ("finish_reason", P, "None"),
        ("raw", P, "<factory>"),
    ],
    "inlumen.codegen.model:ModelClient.complete": [
        ("self", P, NO_DEFAULT), ("system_prompt", K, NO_DEFAULT), ("user_prompt", K, NO_DEFAULT),
        ("json_output", K, NO_DEFAULT), ("max_tokens", K, NO_DEFAULT),
    ],
    "inlumen.codegen.sandbox:DockerSandbox": [("workdir", P, "None"), ("enabled", P, "True")],
    "inlumen.codegen.sandbox:NoSandbox": [("workdir", P, "None"), ("enabled", P, "False")],
    "inlumen.codegen.sandbox:cancel_sandbox_run": [("run_id", P, NO_DEFAULT)],
}

# Attributes that the README documents on result objects (besides their fields).
ATTRIBUTES: dict[str, list[str]] = {
    "inlumen.codegen.run:CodegenResult": ["accepted", "packages", "requests", "write_packages"],
    "inlumen.design.catalog:Catalog": ["default", "fingerprint"],
}

# A custom store implements every method of the GraphStore protocol, so its
# methods and their signatures are part of the public API too. They are compared
# exactly: a new method, or a new parameter even with a default, breaks every
# store that implements the protocol.
GRAPH_STORE_METHODS: dict[str, list[tuple[str, str, str | None]]] = {
    "configure_flow_step": [("self", P, None), ("configuration", P, None)],
    "configure_subpipeline_step": [("self", P, None), ("configuration", P, None)],
    "connect_steps": [
        ("self", P, None), ("source_flow_id", P, None), ("target_flow_id", P, None),
        ("source_port", P, None), ("target_port", P, None), ("allow_fan_out", P, None),
    ],
    "connection_context": [
        ("self", P, None), ("source_flow_id", P, None), ("target_flow_id", P, None),
    ],
    "create_reusable_pipeline": [
        ("self", P, None), ("name", P, None), ("description", P, None), ("graph", P, None),
        ("interface", P, None), ("public_ports", P, None),
    ],
    "create_step": [
        ("self", P, None), ("step", P, None), ("target_port", K, None), ("predecessor", K, "None"),
    ],
    "delete_all_steps": [("self", P, None)],
    "delete_step": [("self", P, None), ("step_uid", P, None)],
    "disconnect_steps": [
        ("self", P, None), ("source_flow_id", P, None), ("target_flow_id", P, None),
        ("source_port", P, None), ("target_port", P, None),
    ],
    "find_predecessor": [("self", P, None), ("flow_id", P, None)],
    "find_reusable_pipeline_by_name": [("self", P, None), ("name", P, None)],
    "find_reusable_pipelines": [
        ("self", P, None), ("pipeline_uid", K, None), ("pipeline_name", K, None),
        ("version_uid", K, None), ("version_name", K, None),
    ],
    "get_graph": [("self", P, None)],
    "get_reusable_pipeline": [("self", P, None), ("pipeline_uid", P, None), ("version_uid", P, None)],
    "insert_step": [
        ("self", P, None), ("step", P, None), ("before_flow_id", K, None),
        ("after_flow_id", K, None), ("new_input_port", K, None), ("new_output_port", K, None),
    ],
    "inspect_subpipeline_step": [("self", P, None), ("flow_id", P, None)],
    "list_reusable_pipelines": [("self", P, None)],
    "overview": [("self", P, None)],
    "restore_graph": [("self", P, None), ("graph", P, None)],
    "upsert_pipeline": [
        ("self", P, None), ("name", P, None), ("description", P, None), ("version", P, None),
    ],
}

EXTRA_PROBES = {DESIGN: "autogen_agentchat", CODEGEN: "pydantic"}


def _has_extra(extra: str | None) -> bool:
    if extra is None:
        return True
    try:
        importlib.import_module(EXTRA_PROBES[extra])
    except ImportError:
        return False
    return True


def _import(module: str):
    extra = PUBLIC_NAMES[module][0]
    if not _has_extra(extra):
        pytest.skip(f"needs the {extra} extra")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return importlib.import_module(module)


def _resolve(target: str):
    module_name, qualified = target.split(":")
    obj = _import(module_name)
    for part in qualified.split("."):
        obj = getattr(obj, part)
    return obj


@pytest.mark.parametrize("module_name", sorted(PUBLIC_NAMES))
def test_declared_public_names(module_name):
    module = _import(module_name)
    declared = getattr(module, "__all__", None)
    assert declared is not None, f"{module_name} has no __all__. {CHANGE_RULE}"
    assert sorted(declared) == sorted(PUBLIC_NAMES[module_name][1]), CHANGE_RULE
    assert len(declared) == len(set(declared)), f"{module_name}.__all__ lists a name twice"
    missing = [name for name in declared if not hasattr(module, name)]
    assert not missing, f"{module_name}.__all__ names {missing}, which the module does not define"


def _parameters(obj) -> list[tuple[str, str, str | None]]:
    return [
        (p.name, p.kind.name, None if p.default is inspect.Parameter.empty else repr(p.default))
        for p in inspect.signature(obj).parameters.values()
        if not p.name.startswith("_")
    ]


POSITIONAL = {"POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD"}
VARIADIC = {"VAR_POSITIONAL", "VAR_KEYWORD"}


def incompatible_changes(
    expected: list[tuple[str, str, str | None]],
    actual: list[tuple[str, str, str | None]],
) -> list[str]:
    """What breaks existing callers when ``expected`` became ``actual``.

    Existing parameters keep their name, kind and default, and the positional
    ones keep their order. A new parameter must be optional (it has a default
    or is ``*args`` / ``**kwargs``), and a new positional one must come after
    the existing positional ones.
    """
    problems = []
    by_name = {name: (kind, default) for name, kind, default in actual}
    for name, kind, default in expected:
        if name not in by_name:
            problems.append(f"parameter {name!r} was removed or renamed")
        elif by_name[name] != (kind, default):
            problems.append(f"parameter {name!r} changed from {(kind, default)} to {by_name[name]}")
    old_positional = [name for name, kind, _ in expected if kind in POSITIONAL]
    new_positional = [name for name, kind, _ in actual if kind in POSITIONAL]
    if new_positional[: len(old_positional)] != old_positional:
        problems.append(f"positional parameters changed order: {old_positional} -> {new_positional}")
    known = {name for name, _, _ in expected}
    for name, kind, default in actual:
        if name not in known and default is None and kind not in VARIADIC:
            problems.append(f"new parameter {name!r} is required")
    return problems


@pytest.mark.parametrize("target", sorted(SIGNATURES))
def test_entry_point_signatures(target):
    # Compatible additions pass; record them in the changelog and in SIGNATURES.
    problems = incompatible_changes(SIGNATURES[target], _parameters(_resolve(target)))
    assert not problems, f"{target}: {'; '.join(problems)}. {CHANGE_RULE}"


def test_compatible_comparison_rules():
    old = [("a", P, None), ("b", K, "1")]
    assert incompatible_changes(old, old) == []
    assert incompatible_changes(old, old + [("c", K, "None")]) == []
    assert incompatible_changes(old, [("a", P, None), ("x", P, "0"), ("b", K, "1")]) == []
    assert incompatible_changes(old, old + [("kw", V, None)]) == []
    assert incompatible_changes(old, old + [("c", K, None)])  # a new required parameter
    assert incompatible_changes(old, [("a", P, None)])  # a removal
    assert incompatible_changes(old, [("a", P, None), ("b", K, "2")])  # a new default
    assert incompatible_changes(old, [("a", K, None), ("b", K, "1")])  # a new kind
    assert incompatible_changes(old, [("x", P, "0"), ("a", P, None), ("b", K, "1")])  # order


@pytest.mark.parametrize("target", sorted(ATTRIBUTES))
def test_documented_attributes(target):
    cls = _resolve(target)
    fields = getattr(cls, "__dataclass_fields__", {})
    missing = [name for name in ATTRIBUTES[target] if not hasattr(cls, name) and name not in fields]
    assert not missing, f"{target} lost {missing}. {CHANGE_RULE}"


def test_graph_store_protocol_methods():
    store = _import("inlumen.design.store")
    methods = {
        name: _parameters(value) for name, value in vars(store.GraphStore).items()
        if not name.startswith("_") and callable(value)
    }
    assert sorted(methods) == sorted(GRAPH_STORE_METHODS), f"GraphStore methods: {CHANGE_RULE}"
    for name, parameters in GRAPH_STORE_METHODS.items():
        assert methods[name] == parameters, f"GraphStore.{name}: {CHANGE_RULE}"


def test_every_pinned_entry_point_is_public():
    # A pinned entry point must be reachable through a declared name.
    for target in SIGNATURES:
        module_name, qualified = target.split(":")
        assert qualified.split(".")[0] in PUBLIC_NAMES[module_name][1], target


BLOCKED_IMPORTS = """
import importlib, importlib.abc, json, sys

BLOCKED = {"autogen_agentchat", "autogen_core", "autogen_ext", "openai",
           "docker", "httpx", "pydantic"}

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError(f"blocked: {name}", name=name)
        return None

sys.meta_path.insert(0, Block())
result = {"imported": [], "failed": {}, "refused": {}}
for name in json.loads(sys.argv[1]):
    try:
        importlib.import_module(name)
        result["imported"].append(name)
    except Exception as error:
        result["failed"][name] = repr(error)
for name in json.loads(sys.argv[2]):
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as error:
        result["refused"][name] = error.name
result["loaded"] = sorted(m for m in sys.modules if m.split(".")[0] in BLOCKED)
print(json.dumps(result))
"""


def test_core_modules_import_without_the_extras():
    # `import inlumen` and the contracts must work without the design and
    # codegen extras. A fresh interpreter blocks the extras' packages.
    core = sorted(name for name, (extra, _) in PUBLIC_NAMES.items() if extra is None)
    needs_extra = ["inlumen.codegen.run", "inlumen.design.run"]
    completed = subprocess.run(
        [sys.executable, "-c", BLOCKED_IMPORTS, json.dumps(core), json.dumps(needs_extra)],
        capture_output=True, text=True, check=True,
    )
    result = json.loads(completed.stdout)
    assert result["failed"] == {}
    assert result["imported"] == core
    assert result["loaded"] == []
    # The blocking works: the entry points that need an extra are refused.
    assert sorted(result["refused"]) == needs_extra
