"""The public API of inlumen-agents: the declared names and the entry-point signatures.

The Stability section of the README says what is public. These tests fail when
a public name or the signature of a documented entry point changes, so that
such a change is made on purpose. Update the expected values here only together
with an entry in CHANGELOG.md.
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
        "ArtifactContractError", "CONTRACT_ID", "assign_output_ports", "atomic_json",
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
        "parse_task_metadata", "public_manifest", "resolve_requirements", "safe_path",
        "task_data_contract", "validate_package",
    ]),
    "inlumen.design": (None, []),
    "inlumen.design.catalog": (DESIGN, ["Catalog"]),
    "inlumen.design.memory_store": (DESIGN, ["InMemoryGraphStore"]),
    "inlumen.design.run": (DESIGN, ["DesignResult", "design", "openai_model_client"]),
    "inlumen.design.store": (DESIGN, [
        "FlowConfiguration", "GraphStore", "NewStep", "Predecessor", "Rows",
        "SubpipelineBinding", "SubpipelineConfiguration", "returned_no_rows",
    ]),
    "inlumen.design.store_contract": (DESIGN, ["SCENARIOS", "observe"]),
    "inlumen.design.team": (DESIGN, ["ProviderAwareGroupChat", "build_design_team"]),
    "inlumen.design.turn": (DESIGN, ["DesignTurn", "GraphAccess", "run_design_turn"]),
    "inlumen.codegen": (None, []),
    "inlumen.codegen.model": (CODEGEN, ["ModelClient", "ModelReply"]),
    "inlumen.codegen.run": (CODEGEN, [
        "CodegenResult", "DockerSandbox", "ModelClient", "NoSandbox", "generate", "http_model",
    ]),
    "inlumen.codegen.sandbox": (CODEGEN, ["DockerSandbox", "NoSandbox", "Sandbox"]),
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
}

# Attributes that the README documents on result objects (besides their fields).
ATTRIBUTES: dict[str, list[str]] = {
    "inlumen.codegen.run:CodegenResult": ["accepted", "packages", "requests", "write_packages"],
    "inlumen.design.catalog:Catalog": ["default", "fingerprint"],
}

# A custom store implements every method of the GraphStore protocol, so the
# set of methods is part of the public API too.
GRAPH_STORE_METHODS = [
    "configure_flow_step", "configure_subpipeline_step", "connect_steps", "connection_context",
    "create_reusable_pipeline", "create_step", "delete_all_steps", "delete_step",
    "disconnect_steps", "find_predecessor", "find_reusable_pipeline_by_name",
    "find_reusable_pipelines", "get_graph", "get_reusable_pipeline", "insert_step",
    "inspect_subpipeline_step", "list_reusable_pipelines", "overview", "restore_graph",
    "upsert_pipeline",
]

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


@pytest.mark.parametrize("target", sorted(SIGNATURES))
def test_entry_point_signatures(target):
    signature = inspect.signature(_resolve(target))
    actual = [
        (p.name, p.kind.name, None if p.default is inspect.Parameter.empty else repr(p.default))
        for p in signature.parameters.values()
        if not p.name.startswith("_")
    ]
    assert actual == SIGNATURES[target], f"{target}: {CHANGE_RULE}"


@pytest.mark.parametrize("target", sorted(ATTRIBUTES))
def test_documented_attributes(target):
    cls = _resolve(target)
    fields = getattr(cls, "__dataclass_fields__", {})
    missing = [name for name in ATTRIBUTES[target] if not hasattr(cls, name) and name not in fields]
    assert not missing, f"{target} lost {missing}. {CHANGE_RULE}"


def test_graph_store_protocol_methods():
    store = _import("inlumen.design.store")
    methods = sorted(
        name for name, value in vars(store.GraphStore).items()
        if not name.startswith("_") and callable(value)
    )
    assert methods == GRAPH_STORE_METHODS, CHANGE_RULE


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
