"""Checks, splits and assembles the generated ``pipeline.py`` module.

The code model writes one ``pipeline.py`` that holds one function per pipeline node,
with signature ``(inputs, output_dir, context)``, plus shared imports, constants and
helpers. This module:

- checks that source against the pipeline contract (``validate_pipeline_source``);
- compiles one standalone program per node, holding only the shared statements that
  node needs (``compile_pipeline_nodes``, ``validate_compiled_equivalence``);
- keeps only selected nodes (``isolate_pipeline_nodes``);
- adds the runner that executes the whole plan (``compose_pipeline_program``);
- replaces single node functions during repair (``split_node_functions``,
  ``replace_node_functions``, ``outline_module``);
- writes a model-free module (``deterministic_pipeline_source``).

It is used by ``generator.py`` and ``llm.py``. The runner and helper sources returned
by the private ``_..._runner``, ``_..._adapter`` and ``_fallback_helpers`` functions
are code that runs inside the generated programs.
"""

from __future__ import annotations

import ast
import keyword
import re
from dataclasses import dataclass
from typing import Any

from .schemas import ValidationReport
from inlumen.contracts import artifact_runtime_source

ALLOWED_TOP_LEVEL = (
    ast.Import,
    ast.ImportFrom,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Assign,
    ast.AnnAssign,
)
BANNED_IMPORTS = {"subprocess", "socket", "ftplib", "paramiko"}


class PipelineCompilerError(ValueError):
    """Raised when pipeline source breaks the contract or cannot be edited as asked."""

    pass


@dataclass(frozen=True)
class CompiledNode:
    """The standalone ``main.py`` source compiled for one pipeline node."""

    flow_id: str
    function_name: str
    source: str


def function_name_for_flow_id(flow_id: str) -> str:
    """Return the Python function name used for a node: ``node_<flow id fragment>``.

    Runs of non-word characters become ``_`` and the fragment is lower-cased; an
    empty fragment becomes ``node``, and one that starts with a digit or is a
    keyword gets the prefix ``n_``. Distinct flow IDs can map to the same name (for
    example ``a-b`` and ``a_b``).
    """
    fragment = re.sub(r"\W+", "_", str(flow_id or "")).strip("_").lower()
    if not fragment:
        fragment = "node"
    if fragment[0].isdigit() or keyword.iskeyword(fragment):
        fragment = f"n_{fragment}"
    return f"node_{fragment}"


def validate_pipeline_source(
    source: str,
    node_functions: dict[str, str],
) -> ValidationReport:
    """Check ``pipeline.py`` statically against the pipeline contract.

    ``node_functions`` maps flow IDs to function names. Errors are reported, never
    raised. The source must parse; its top level may hold only imports, function
    and class definitions, and assignments of literal values; it may not import
    ``BANNED_IMPORTS`` or call ``eval``, ``exec``, ``__import__`` or ``os.system``
    anywhere. Every node function must exist at top level, be synchronous, take the
    positional arguments ``(inputs, output_dir, context)``, and not refer to another
    node function by name.
    """
    checks = [
        "pipeline_python_syntax",
        "pipeline_top_level_purity",
        "pipeline_node_function_contract",
        "pipeline_cross_node_isolation",
        "pipeline_unsafe_import_scan",
        "pipeline_unsafe_call_scan",
    ]
    errors: list[str] = []
    try:
        tree = ast.parse(source, filename="pipeline.py")
    except SyntaxError as exc:
        return ValidationReport(
            status="invalid",
            checks=checks,
            errors=[f"pipeline.py has invalid syntax: {exc}"],
        )

    definitions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    node_names = set(node_functions.values())
    for statement in tree.body:
        if not isinstance(statement, ALLOWED_TOP_LEVEL):
            errors.append(
                "pipeline.py contains executable top-level statement: "
                f"{statement.__class__.__name__}"
            )
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            value = statement.value
            try:
                ast.literal_eval(value)
            except (ValueError, TypeError):
                target = (
                    ", ".join(ast.unparse(item) for item in statement.targets)
                    if isinstance(statement, ast.Assign)
                    else ast.unparse(statement.target)
                )
                expression = ast.unparse(value)
                errors.append(
                    "pipeline.py top-level assignment "
                    f"{target} at line {statement.lineno} is executable: "
                    f"{expression[:200]}. Move calls, comprehensions, and runtime "
                    "device/model initialization into the helper or node function "
                    "that uses them; module-level constants must be literal values."
                )
    for statement in ast.walk(tree):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            names = (
                [alias.name for alias in statement.names]
                if isinstance(statement, ast.Import)
                else [statement.module or ""]
            )
            for name in names:
                root = name.split(".", 1)[0]
                if root in BANNED_IMPORTS:
                    errors.append(f"pipeline.py imports banned module: {root}")
        if isinstance(statement, ast.Call):
            if isinstance(statement.func, ast.Name) and statement.func.id in {
                "eval",
                "exec",
                "__import__",
            }:
                errors.append(f"pipeline.py calls banned function: {statement.func.id}")
            if (
                isinstance(statement.func, ast.Attribute)
                and isinstance(statement.func.value, ast.Name)
                and statement.func.value.id == "os"
                and statement.func.attr == "system"
            ):
                errors.append("pipeline.py calls banned function: os.system")

    for flow_id, function_name in node_functions.items():
        function = definitions.get(function_name)
        if function is None:
            errors.append(
                f"Pipeline node {flow_id} is missing function {function_name}"
            )
            continue
        if isinstance(function, ast.AsyncFunctionDef):
            errors.append(f"Pipeline node function {function_name} must be synchronous")
            continue
        positional = [*function.args.posonlyargs, *function.args.args]
        if [argument.arg for argument in positional] != [
            "inputs",
            "output_dir",
            "context",
        ]:
            errors.append(
                f"{function_name} must have signature (inputs, output_dir, context)"
            )
        referenced = {
            item.id
            for item in ast.walk(function)
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)
        }
        forbidden = sorted((referenced & node_names) - {function_name})
        if forbidden:
            errors.append(
                f"{function_name} directly calls other node functions: "
                f"{', '.join(forbidden)}"
            )

    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
    )


def compile_pipeline_nodes(
    source: str,
    node_functions: dict[str, str],
) -> list[CompiledNode]:
    """Build one standalone program per node, in the order of ``node_functions``.

    Each program holds the top-level statements the node function needs
    (``transitive_shared_statements``), the function itself, and a ``__main__``
    entry point that reads inputs and parameters from the environment, calls the
    function in a work directory, validates its outputs against the data contract
    and writes an output receipt. Raises ``PipelineCompilerError`` when
    ``validate_pipeline_source`` reports errors.
    """
    report = validate_pipeline_source(source, node_functions)
    if report.status == "invalid":
        raise PipelineCompilerError("; ".join(report.errors))
    tree = ast.parse(source, filename="pipeline.py")
    node_names = set(node_functions.values())
    definitions: dict[str, ast.stmt] = {}
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            definitions[statement.name] = statement

    compiled: list[CompiledNode] = []
    for flow_id, function_name in node_functions.items():
        target = definitions[function_name]
        shared_statements = transitive_shared_statements(
            tree.body,
            target,
            node_names,
        )
        module = ast.Module(
            body=[
                *shared_statements,
                target,
                *ast.parse(_node_runtime_adapter(function_name)).body,
            ],
            type_ignores=[],
        )
        ast.fix_missing_locations(module)
        compiled.append(
            CompiledNode(
                flow_id=flow_id,
                function_name=function_name,
                source=ast.unparse(module).strip() + "\n",
            )
        )
    return compiled


def isolate_pipeline_nodes(
    source: str,
    node_functions: dict[str, str],
    selected_flow_ids: set[str],
) -> str:
    """Return the canonical source needed to execute only selected nodes.

    Keeps the selected node functions and the top-level statements they need, in
    their original order; the result is regenerated with ``ast.unparse``, so
    comments are lost. Raises ``PipelineCompilerError`` when the source is invalid
    or a selected flow ID is not in ``node_functions``.
    """
    report = validate_pipeline_source(source, node_functions)
    if report.status == "invalid":
        raise PipelineCompilerError("; ".join(report.errors))
    unknown = selected_flow_ids - set(node_functions)
    if unknown:
        raise PipelineCompilerError(
            "Cannot isolate unknown pipeline nodes: " + ", ".join(sorted(unknown))
        )

    tree = ast.parse(source, filename="pipeline.py")
    node_names = set(node_functions.values())
    definitions = {
        statement.name: statement
        for statement in tree.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    required_statement_ids: set[int] = set()
    selected_names = {
        node_functions[flow_id] for flow_id in selected_flow_ids
    }
    for function_name in selected_names:
        target = definitions[function_name]
        required_statement_ids.update(
            id(statement)
            for statement in transitive_shared_statements(
                tree.body,
                target,
                node_names,
            )
        )

    selected_statements = [
        statement
        for statement in tree.body
        if id(statement) in required_statement_ids
        or (
            isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and statement.name in selected_names
        )
    ]
    module = ast.Module(body=selected_statements, type_ignores=[])
    ast.fix_missing_locations(module)
    return ast.unparse(module).strip() + "\n"


def statement_source(lines: list[str], statement: ast.stmt) -> str:
    """The source lines of one top-level statement, with its decorators."""
    first_line = min(
        [statement.lineno, *(item.lineno for item in getattr(statement, "decorator_list", []))]
    )
    return "\n".join(lines[first_line - 1 : statement.end_lineno or first_line])


def split_node_functions(
    functions_py: str,
    function_names: list[str],
) -> tuple[dict[str, str], str]:
    """Split one source into the named function definitions and the rest.

    Returns a map from function name to its source text (with decorators) and the
    other top-level statements joined by blank lines. Raises
    ``PipelineCompilerError`` when the source does not parse.
    """
    try:
        body = ast.parse(functions_py).body
    except SyntaxError as exc:
        raise PipelineCompilerError(
            f"Repaired functions have invalid syntax: {exc}"
        ) from exc
    lines = functions_py.splitlines()
    replacements: dict[str, str] = {}
    helpers: list[str] = []
    for statement in body:
        if (
            isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and statement.name in function_names
        ):
            replacements[statement.name] = statement_source(lines, statement)
        else:
            helpers.append(statement_source(lines, statement))
    return replacements, "\n\n\n".join(helpers)


def outline_module(source: str, shown: set[str], node_functions: set[str]) -> str:
    """``source`` with the bodies of the node functions not in ``shown`` left out.

    Imports, constants and helpers stay, so a repair of the shown functions
    sees every name it may use without reading the other steps.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    lines = source.splitlines()
    hidden = [
        statement for statement in tree.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
        and statement.name in node_functions - shown
        and statement.body[0].lineno > statement.lineno
    ]
    for statement in sorted(hidden, key=lambda item: item.lineno, reverse=True):
        first = statement.body[0].lineno
        lines[first - 1 : statement.end_lineno] = ["    ...  # unchanged, not shown"]
    return "\n".join(lines) + "\n"


def _new_helper_source(tree: ast.Module, helpers_py: str) -> tuple[str, str]:
    """The imports and the other helper statements the module does not have yet.

    Imports always pass. A definition the module already has, unchanged, is
    dropped; a changed one is an error, because other nodes may rely on it.
    """
    if not helpers_py.strip():
        return "", ""
    try:
        helper_body = ast.parse(helpers_py).body
    except SyntaxError as exc:
        raise PipelineCompilerError(f"helpers_py has invalid syntax: {exc}") from exc
    existing: dict[str, ast.stmt] = {}
    for statement in tree.body:
        if not isinstance(statement, (ast.Import, ast.ImportFrom)):
            for name in provided_names(statement):
                existing[name] = statement
    lines = helpers_py.splitlines()
    kept: list[str] = []
    imports: list[str] = []
    clashes: set[str] = set()
    for statement in helper_body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            imports.append(statement_source(lines, statement))
            continue
        names = (
            set() if isinstance(statement, (ast.Import, ast.ImportFrom))
            else provided_names(statement) & existing.keys()
        )
        changed = {
            name for name in names
            if ast.dump(existing[name]) != ast.dump(statement)
        }
        clashes.update(changed)
        if not names:
            kept.append(statement_source(lines, statement))
    if clashes:
        raise PipelineCompilerError(
            "helpers_py redefines existing names: " + ", ".join(sorted(clashes))
        )
    return "\n".join(imports), "\n\n\n".join(kept)


def _first_code_line(tree: ast.Module) -> int:
    """The line of the first statement after the docstring and __future__ imports."""
    for index, statement in enumerate(tree.body):
        docstring = (
            index == 0
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        )
        future = isinstance(statement, ast.ImportFrom) and statement.module == "__future__"
        if not docstring and not future:
            return min([statement.lineno, *(item.lineno for item in getattr(statement, "decorator_list", []))])
    return len(tree.body) and (tree.body[-1].end_lineno or 0) + 1 or 1


def replace_node_functions(
    source: str,
    replacements: dict[str, str],
    helpers_py: str = "",
) -> str:
    """Return ``source`` with the named top-level functions replaced.

    Every other line is kept as written. ``helpers_py`` holds new imports and
    new helper definitions. Its imports go to the top of the module, so every
    definition can use them (annotations are evaluated when a function is
    defined); its definitions go before the first replaced function and may
    not redefine a name the module already defines.
    """
    try:
        tree = ast.parse(source, filename="pipeline.py")
    except SyntaxError as exc:
        raise PipelineCompilerError(f"pipeline.py has invalid syntax: {exc}") from exc
    definitions = {
        statement.name: statement
        for statement in tree.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    spans: list[tuple[int, int, str]] = []
    for name, text in replacements.items():
        target = definitions.get(name)
        if target is None:
            raise PipelineCompilerError(f"Cannot replace unknown function {name}")
        text = str(text or "").strip("\n")
        try:
            body = ast.parse(text).body
        except SyntaxError as exc:
            raise PipelineCompilerError(
                f"Replacement for {name} has invalid syntax: {exc}"
            ) from exc
        if (
            len(body) != 1
            or not isinstance(body[0], (ast.FunctionDef, ast.AsyncFunctionDef))
            or body[0].name != name
        ):
            raise PipelineCompilerError(
                f"Replacement for {name} must be exactly one definition of {name}"
            )
        first_line = min(
            [target.lineno, *(item.lineno for item in target.decorator_list)]
        )
        spans.append((first_line, target.end_lineno or first_line, text))
    if not spans:
        return source

    imports, helpers = _new_helper_source(tree, str(helpers_py or ""))

    lines = source.splitlines()
    spans.sort()
    for index, (first_line, last_line, text) in reversed(list(enumerate(spans))):
        block = text.splitlines()
        if index == 0 and helpers:
            block = [*helpers.splitlines(), "", "", *block]
        lines[first_line - 1 : last_line] = block
    if imports:
        top = _first_code_line(tree) - 1
        lines[top:top] = imports.splitlines()
    return "\n".join(lines) + "\n"


def transitive_shared_statements(
    body: list[ast.stmt],
    target: ast.stmt,
    node_names: set[str],
) -> list[ast.stmt]:
    """Select only top-level definitions needed by one node function.

    Starts from the names ``target`` loads and follows the statements that define
    them, then the names those statements load, and so on. Node functions are never
    selected, and ``from __future__`` imports always are. Returns the statements in
    their original order, without ``target``.
    """
    providers: dict[str, int] = {}
    always_include: set[int] = set()
    for index, statement in enumerate(body):
        if isinstance(statement, ast.ImportFrom) and statement.module == "__future__":
            always_include.add(index)
        if (
            isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and statement.name in node_names
        ):
            continue
        for name in provided_names(statement):
            providers[name] = index

    required_indices = set(always_include)
    pending = list(loaded_names(target))
    visited_names: set[str] = set()
    while pending:
        name = pending.pop()
        if name in visited_names:
            continue
        visited_names.add(name)
        index = providers.get(name)
        if index is None or index in required_indices:
            continue
        statement = body[index]
        required_indices.add(index)
        pending.extend(loaded_names(statement))

    return [
        statement for index, statement in enumerate(body) if index in required_indices
    ]


def provided_names(statement: ast.stmt) -> set[str]:
    """Return the module-level names a top-level statement binds.

    Covers imports (``*`` imports bind nothing here), function and class
    definitions, and assignments; other statements bind nothing.
    """
    if isinstance(statement, ast.Import):
        return {
            alias.asname or alias.name.split(".", 1)[0] for alias in statement.names
        }
    if isinstance(statement, ast.ImportFrom):
        return {
            alias.asname or alias.name for alias in statement.names if alias.name != "*"
        }
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {statement.name}
    if isinstance(statement, ast.Assign):
        return {
            item.id
            for target in statement.targets
            for item in ast.walk(target)
            if isinstance(item, ast.Name)
        }
    if isinstance(statement, ast.AnnAssign):
        return {
            item.id for item in ast.walk(statement.target) if isinstance(item, ast.Name)
        }
    return set()


def loaded_names(node: ast.AST) -> set[str]:
    """Return every bare name read anywhere inside ``node``, local names included."""
    return {
        item.id
        for item in ast.walk(node)
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)
    }


def validate_compiled_equivalence(
    canonical_source: str,
    compiled_nodes: list[CompiledNode],
    node_functions: dict[str, str],
) -> ValidationReport:
    """Check that compiled node programs kept the canonical node functions.

    For each compiled node, its function must have the same AST as in
    ``canonical_source`` (positions ignored), and no other node function may appear
    in its program. Errors are reported, not raised.
    """
    checks = [
        "compiled_node_ast_equivalence",
        "compiled_node_excludes_other_nodes",
    ]
    errors: list[str] = []
    canonical_tree = ast.parse(canonical_source, filename="pipeline.py")
    canonical_definitions = {
        node.name: node
        for node in canonical_tree.body
        if isinstance(node, ast.FunctionDef)
    }
    all_node_names = set(node_functions.values())
    for compiled in compiled_nodes:
        tree = ast.parse(compiled.source, filename=f"{compiled.flow_id}/main.py")
        definitions = {
            node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        expected = canonical_definitions.get(compiled.function_name)
        actual = definitions.get(compiled.function_name)
        if expected is None or actual is None:
            errors.append(
                f"Compiled node {compiled.flow_id} is missing {compiled.function_name}."
            )
            continue
        if ast.dump(expected, include_attributes=False) != ast.dump(
            actual,
            include_attributes=False,
        ):
            errors.append(
                f"Compiled node {compiled.flow_id} changed the canonical "
                f"implementation of {compiled.function_name}."
            )
        leaked = sorted((set(definitions) & all_node_names) - {compiled.function_name})
        if leaked:
            errors.append(
                f"Compiled node {compiled.flow_id} contains other node "
                f"implementations: {', '.join(leaked)}"
            )
    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
    )


def compose_pipeline_program(
    source: str,
    plan: dict[str, Any],
) -> str:
    """Return one executable program that runs every node of ``plan``.

    ``plan["nodes"]`` gives each node's ``flow_id`` and ``function_name``. For a plan
    with ``schema_version`` ``inlumen.pipeline-plan@2``, the program embeds the
    compiled node programs and runs each one as a separate Python subprocess,
    independent nodes in parallel. For other plans, the source is kept and a runner
    is appended that calls the node functions in-process, one after another, in
    plan order. Raises ``PipelineCompilerError`` when the source is invalid.
    """
    report = validate_pipeline_source(
        source,
        {str(node["flow_id"]): str(node["function_name"]) for node in plan["nodes"]},
    )
    if report.status == "invalid":
        raise PipelineCompilerError("; ".join(report.errors))
    if plan.get("schema_version") == "inlumen.pipeline-plan@2":
        compiled = compile_pipeline_nodes(source, {str(n["flow_id"]): str(n["function_name"]) for n in plan["nodes"]})
        return _artifact_runtime_source() + "\n" + f"INLUMEN_PIPELINE_PLAN = {plan!r}\nCOMPILED_NODES = { {n.flow_id: n.source for n in compiled}!r}\n" + _compiled_pipeline_runner()
    return (
        source.rstrip()
        + "\n\n"
        + f"INLUMEN_PIPELINE_PLAN = {plan!r}\n\n"
        + _pipeline_runtime_adapter()
        + "\n"
    )


def _compiled_pipeline_runner() -> str:
    """Return the runner source for ``inlumen.pipeline-plan@2`` programs.

    The runner writes each node's compiled program to ``.runtime/<flow_id>`` under
    the output directory and runs it in a subprocess, at most
    ``INLUMEN_MAX_PARALLEL_STEPS`` at a time (default: the smaller of 4 and the CPU
    count). It relies on names defined by the artifact runtime source placed before
    it.
    """
    return r'''
import subprocess
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

class _NodeFailed(Exception):
    """A node's program exited with an error; its own output says why."""


def _run_compiled_pipeline():
    root = Path(os.environ.get("PIPELINE_OUTPUT_DIR") or os.environ["INLUMEN_OUTPUT_DIR"]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    input_manifest = json.loads(Path(os.environ["INLUMEN_INPUT_MANIFEST"]).read_text())
    supplied = input_manifest.get("inputs", [])
    produced = {}
    def _run_node(node):
        flow_id = node["flow_id"]
        work = root / ".runtime" / flow_id
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True, exist_ok=True)
        (root / ".runtime" / (flow_id + ".json")).unlink(missing_ok=True)
        script = work / "main.py"
        script.write_text(COMPILED_NODES[flow_id])
        output = work / "publish"
        destination = root / "nodes" / flow_id
        if destination.exists():
            shutil.rmtree(destination)
        input_dir = root / ".inputs" / flow_id
        bindings = []
        for declared in node.get("inputs", []):
            parent = declared.get("source_node")
            if parent:
                # Several outputs: bind the artifact published on the connected port.
                candidates = produced[parent]
                if len(candidates) > 1:
                    candidates = [item for item in candidates if item.get("port") == declared.get("source_port")]
                if len(candidates) != 1:
                    raise RuntimeError(f"Node {flow_id}: no single output of {parent} on port {declared.get('source_port')!r}")
                artifact = candidates[0]
                bindings.append({"source_dir": str(root / "nodes" / parent),
                    "artifact": artifact, "filename": declared["filename"],
                    "source_node": parent, "connection_id": declared.get("connection_id", ""),
                    "target_port": declared.get("target_port", "")})
        if bindings:
            inputs = stage_bound_artifacts(bindings, input_dir)
        else:
            names = set(node.get("input_filenames", []))
            inputs = [item for item in supplied if item.get("filename") in names]
            input_dir.mkdir(parents=True, exist_ok=True)
            # Source inputs may be multiple uploaded files only for a declared bundle.
            inputs = stage_bound_artifacts([{"source_dir": str(Path(item["path"]).parent),
                "artifact": {**item, "name": item.get("name") or Path(item["filename"]).stem,
                    "filename": Path(item["path"]).name}, "filename": item["filename"]} for item in inputs], input_dir)
        contract = {"contract_id": CONTRACT_ID, "version": "2", "inputs": node.get("inputs", []), "outputs": node.get("outputs", [])}
        env = {**os.environ, **prepare_node_environment(input_dir, output, work, inputs, contract,
            node.get("descriptor", {}).get("parameters", {}))}
        status = subprocess.run([sys.executable, str(script)], env=env).returncode
        if status:
            raise _NodeFailed(flow_id, status)
        actual = json.loads((work / "outputs.json").read_text())["outputs"]
        if contract["outputs"]:
            actual = validate_result(output, contract["outputs"], actual, producer=flow_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        publish_artifact_directory(output, destination)
        actual = [{**item, "path": str(destination / item["filename"]), "source_node": flow_id} for item in actual]
        atomic_json(root / ".runtime" / (flow_id + ".json"), {"outputs": actual})
        return actual

    # Independent branches run concurrently: a node starts as soon as every
    # node it depends on has published, up to INLUMEN_MAX_PARALLEL_STEPS.
    nodes = {node["flow_id"]: node for node in INLUMEN_PIPELINE_PLAN["nodes"]}
    depends_on = {
        flow_id: {parent for parent in node.get("parents", [])}
        | {item["source_node"] for item in node.get("inputs", []) if item.get("source_node")}
        for flow_id, node in nodes.items()
    }
    limit = max(1, int(os.environ.get("INLUMEN_MAX_PARALLEL_STEPS") or min(4, os.cpu_count() or 1)))
    pending = list(nodes)
    running = {}
    with ThreadPoolExecutor(max_workers=limit) as pool:
        while pending or running:
            for flow_id in [item for item in pending if depends_on[item] <= produced.keys()]:
                if len(running) >= limit:
                    break
                pending.remove(flow_id)
                running[pool.submit(_run_node, nodes[flow_id])] = flow_id
            if not running:
                raise RuntimeError("Pipeline nodes wait on each other: " + ", ".join(pending))
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                flow_id = running.pop(future)
                try:
                    produced[flow_id] = future.result()
                except BaseException:
                    pending.clear()  # start nothing new; let running nodes finish
                    for other in running:
                        other.cancel()
                    raise
    parents = {parent for node in INLUMEN_PIPELINE_PLAN["nodes"] for parent in node.get("parents", [])}
    final = [item for node in INLUMEN_PIPELINE_PLAN["nodes"] if node["flow_id"] not in parents for item in produced[node["flow_id"]]]
    atomic_json(os.environ.get("INLUMEN_OUTPUT_MANIFEST") or root / "output_manifest.json", {"outputs": final})

if __name__ == "__main__":
    try:
        _run_compiled_pipeline()
    except _NodeFailed as failure:
        # The node already printed its error; a second traceback would hide it.
        sys.exit(f"Node {failure.args[0]}: the step's program exited with status {failure.args[1]}. Its error is printed above.")
'''


def deterministic_pipeline_source(plan: dict[str, Any]) -> str:
    """Return a ``pipeline.py`` written without a model.

    Each node function calls a fixed helper. A ``model_training`` node with a
    ``classical_ml`` plan trains a random forest on its first CSV/TSV input; every
    other node copies a matching input of the same kind and format, or else writes
    a default file of the declared format (with the schema's required JSON keys).
    Apart from classical ML training, these outputs do not do the described task.
    Each plan node needs ``function_name`` and ``outputs``.
    """
    functions = []
    for node in plan["nodes"]:
        task_profile = node.get("task_profile") or {}
        implementation = node.get("implementation_plan") or {}
        materializer = (
            "_inlumen_train_classical_ml"
            if task_profile.get("name") == "model_training"
            and implementation.get("execution_profile") == "classical_ml"
            else "_inlumen_materialize"
        )
        functions.append(
            "\n".join(
                [
                    (f"def {node['function_name']}(inputs, output_dir, context):"),
                    (
                        f"    return {materializer}("
                        f"inputs, output_dir, {node['outputs']!r}, context)"
                    ),
                ]
            )
        )
    return _fallback_helpers().rstrip() + "\n\n" + "\n\n".join(functions) + "\n"


def _artifact_runtime_source() -> str:
    return artifact_runtime_source()


def _node_runtime_adapter(function_name: str) -> str:
    """Return the artifact runtime and the ``__main__`` entry point of one node program."""
    return _artifact_runtime_source() + f'''

def _inlumen_node_main():
    import os
    import json
    from pathlib import Path
    input_dir = Path(os.environ.get("PIPELINE_INPUT_DIR", "/workspace/input"))
    output_dir = Path(os.environ.get("PIPELINE_OUTPUT_DIR") or os.environ.get("INLUMEN_OUTPUT_DIR", "/workspace/output"))
    work_dir = Path(os.environ.get("PIPELINE_WORK_DIR") or str(output_dir.parent / ("." + output_dir.name + "-runtime")))
    work_dir.mkdir(parents=True, exist_ok=True)
    context_path = Path(os.environ.get("INLUMEN_CONTEXT_PATH") or str(Path(__file__).with_name("node-manifest.json")))
    context = json.loads(context_path.read_text()) if context_path.is_file() else {{}}
    contract = context.get("data_contract") or {{}}
    manifest_path = Path(os.environ.get("INLUMEN_INPUT_MANIFEST", ""))
    if manifest_path.is_file():
        inputs = json.loads(manifest_path.read_text()).get("inputs", [])
    else:
        inputs = [validate_artifact(input_dir, item) for item in contract.get("inputs", [])]
    for declaration in contract.get("inputs", []):
        if not declaration.get("connection_id"):
            continue
        matches = [item for item in inputs if item.get("connection_id") == declaration["connection_id"]]
        if len(matches) != 1:
            raise ArtifactContractError("Expected exactly one artifact for connection " + declaration["connection_id"])
        expected = {{**matches[0], **declaration, "filename": matches[0]["filename"]}}
        validate_artifact(input_dir, expected)
    context["parameters"] = json.loads(os.environ.get("INLUMEN_PARAMS_JSON") or os.environ.get("PIPELINE_PARAMS_JSON") or json.dumps(context.get("parameters", {{}})))
    output_dir.mkdir(parents=True, exist_ok=True)
    previous = Path.cwd()
    try:
        os.chdir(work_dir)
        outputs = {function_name}(inputs, output_dir.resolve(), context)
    finally:
        os.chdir(previous)
    if contract.get("outputs"):
        outputs = validate_result(output_dir, contract["outputs"], outputs, producer=context.get("flow_id", "{function_name}"))
    elif not isinstance(outputs, list):
        raise ArtifactContractError("Node must return artifact descriptors")
    elif contract.get("contract_id") == CONTRACT_ID and outputs:
        raise ArtifactContractError("Terminal node returned an undeclared artifact")
    receipt = Path(os.environ.get("INLUMEN_OUTPUT_MANIFEST") or str(work_dir / "outputs.json"))
    atomic_json(receipt, {{"schema_version": "inlumen.output-manifest@2", "outputs": outputs}})


if __name__ == "__main__":
    _inlumen_node_main()
'''.strip()


def _pipeline_runtime_adapter() -> str:
    """Return the in-process runner for plans that are not ``inlumen.pipeline-plan@2``.

    The runner calls the node functions in plan order, passes parent outputs on,
    and writes one receipt per node under ``.runtime`` and an output manifest that
    lists the outputs of nodes no other node names as parent.
    """
    return _artifact_runtime_source() + "\n" + """
def _inlumen_pipeline_load(path):
    import json as _json
    from pathlib import Path as _Path
    _path = _Path(path)
    if not path or not _path.is_file():
        return {}
    return _json.loads(_path.read_text(encoding="utf-8"))


def _inlumen_pipeline_main():
    import json as _json
    import os as _os
    from pathlib import Path as _Path
    _manifest_path = _Path(_os.environ.get("INLUMEN_INPUT_MANIFEST", ""))
    _input_dir = _Path(
        _os.environ.get("PIPELINE_INPUT_DIR")
        or (str(_manifest_path.parent) if _manifest_path else "/workspace/input")
    )
    _output_root = _Path(
        _os.environ.get("PIPELINE_OUTPUT_DIR")
        or _os.environ.get("INLUMEN_OUTPUT_DIR", "/workspace/output")
    )
    _output_manifest_path = _Path(
        _os.environ.get("INLUMEN_OUTPUT_MANIFEST", str(_output_root / "output_manifest.json"))
    )
    _context = _inlumen_pipeline_load(
        _os.environ.get("INLUMEN_CONTEXT_PATH", "")
    )
    _manifest = _inlumen_pipeline_load(_manifest_path) if _manifest_path.is_file() else {{
        "inputs": [
            {{"filename": _path.relative_to(_input_dir).as_posix(), "path": str(_path)}}
            for _path in sorted(_input_dir.rglob("*"))
            if _path.is_file()
        ]
    }}
    _root_inputs = _manifest.get("inputs") or _manifest.get("files") or []
    _produced = {}
    _nodes = INLUMEN_PIPELINE_PLAN["nodes"]
    for _node in _nodes:
        _flow_id = _node["flow_id"]
        _parents = _node.get("parents") or []
        _inputs = []
        for _parent in _parents:
            _inputs.extend(_produced.get(_parent, []))
        _filenames = set(_node.get("input_filenames") or [])
        _direct = [
            _item for _item in _root_inputs
            if not _filenames or _item.get("filename") in _filenames
        ]
        if not _parents:
            _inputs.extend(_direct or _root_inputs)
        elif _filenames:
            _inputs.extend([_item for _item in _direct if _item not in _inputs])
        _bound_inputs = []
        for _index, _item in enumerate(_inputs):
            _declaration = next((d for d in _node.get("inputs", [])
                if d.get("source_node") == _item.get("source_node") and d.get("source_node")), {})
            _bound_inputs.append({**_item, **{k: v for k, v in _declaration.items()
                if k in {"connection_id", "target_port"}}})
        _inputs = _bound_inputs
        _node_dir = _output_root / "nodes" / _flow_id
        _node_dir.mkdir(parents=True, exist_ok=True)
        _node_context = {
            **_context,
            "flow_id": _flow_id,
            "pipeline": INLUMEN_PIPELINE_PLAN.get("pipeline", {}),
            "node": _node.get("descriptor", {}),
            "parameters": (_node.get("descriptor", {}).get("parameters") or {}),
        }
        _outputs = globals()[_node["function_name"]](
            _inputs, _node_dir, _node_context
        )
        if not isinstance(_outputs, list):
            raise TypeError(
                f"{_node['function_name']} must return a list of output descriptors"
            )
        _expected_outputs = (
            _node.get("outputs") if isinstance(_node.get("outputs"), list) else []
        )
        _normalized_outputs = []
        for _index, _item in enumerate(_outputs):
            if not isinstance(_item, dict):
                raise TypeError(
                    f"{_node['function_name']} output descriptors must be objects"
                )
            _expected = next(
                (
                    _candidate for _candidate in _expected_outputs
                    if isinstance(_candidate, dict)
                    and (
                        (_item.get("name") and _candidate.get("name") == _item.get("name"))
                        or (
                            _item.get("filename")
                            and _candidate.get("filename") == _item.get("filename")
                        )
                    )
                ),
                _expected_outputs[_index]
                if _index < len(_expected_outputs)
                and isinstance(_expected_outputs[_index], dict)
                else {},
            )
            _normalized = {**_expected, **_item}
            _path = _Path(
                str(_normalized.get("path") or _normalized.get("filename") or "")
            )
            if not _path.is_absolute():
                _path = _node_dir / _path
            _normalized["path"] = str(_path)
            _normalized.setdefault("filename", _path.name)
            if not _path.is_file() and not _path.is_dir():
                raise FileNotFoundError(
                    f"Node {_flow_id} declared missing output: {_path}"
                )
            _normalized_outputs.append(_normalized)
        _outputs = _normalized_outputs
        if INLUMEN_PIPELINE_PLAN.get("schema_version") == "inlumen.pipeline-plan@2" and _expected_outputs:
            _outputs = validate_result(_node_dir, _expected_outputs, _outputs, producer=_flow_id)
        _outputs = [{**item, "source_node": _flow_id} for item in _outputs]
        _produced[_flow_id] = _outputs
        _receipt_dir = _output_root / ".runtime"
        _receipt_dir.mkdir(parents=True, exist_ok=True)
        (_receipt_dir / (_flow_id + ".json")).write_text(
            _json.dumps({
                "schema_version": "inlumen.output-manifest@1",
                "flow_id": _flow_id,
                "outputs": _outputs,
            }, indent=2, sort_keys=True) + "\\n",
            encoding="utf-8",
        )
    _parent_ids = {
        _parent
        for _node in _nodes
        for _parent in (_node.get("parents") or [])
    }
    _sink_ids = [
        _node["flow_id"] for _node in _nodes
        if _node["flow_id"] not in _parent_ids
    ]
    _final_outputs = [
        _item
        for _flow_id in _sink_ids
        for _item in _produced.get(_flow_id, [])
    ]
    _output_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    _output_manifest_path.write_text(
        _json.dumps({
            "schema_version": "inlumen.output-manifest@1",
            "outputs": _final_outputs,
        }, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    _inlumen_pipeline_main()
""".strip()


def _fallback_helpers() -> str:
    """Return the helper source used by ``deterministic_pipeline_source``."""
    return """
import csv
import json
import pickle
import shutil
from pathlib import Path


def _inlumen_default_json(schema, inputs, context):
    required = schema.get("required", []) if isinstance(schema, dict) else []
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    result = {"status": "generated", "input_count": len(inputs)}
    for key in required:
        spec = properties.get(key, {}) if isinstance(properties, dict) else {}
        kind = spec.get("type")
        if key == "metrics":
            result[key] = {"input_count": len(inputs)}
        elif key == "target_column":
            enum = spec.get("enum") if isinstance(spec, dict) else None
            result[key] = str(enum[0]) if enum else ""
        elif kind == "array":
            result[key] = []
        elif kind == "object":
            result[key] = {}
        elif kind == "number":
            result[key] = 0
        elif kind == "integer":
            result[key] = 0
        elif kind == "boolean":
            result[key] = False
        else:
            result[key] = ""
    return result


def _inlumen_json_satisfies_schema(path, schema):
    if not isinstance(schema, dict) or not schema:
        return True
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    required = schema.get("required", [])
    if schema.get("type") == "object" and not isinstance(value, dict):
        return False
    return not isinstance(required, list) or all(
        key in value for key in required
    )


def _inlumen_materialize(inputs, output_dir, specs, context):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for spec in specs:
        name = spec.get("name") or "output"
        file_format = spec.get("format") or "json"
        filename = spec.get("filename") or f"{name}.{file_format}"
        path = output_dir / filename
        matching = next(
            (
                item for item in inputs
                if item.get("kind") == spec.get("kind")
                and (
                    not spec.get("format")
                    or item.get("format") == spec.get("format")
                )
            ),
            None,
        )
        if matching and matching.get("path"):
            source = Path(str(matching["path"]))
            if (
                source.is_file()
                and (
                    file_format != "json"
                    or _inlumen_json_satisfies_schema(
                        source,
                        spec.get("schema") or {},
                    )
                )
            ):
                shutil.copy2(source, path)
        if not path.exists():
            if file_format in {"pickle", "pkl"}:
                with path.open("wb") as handle:
                    pickle.dump(
                        {"status": "generated", "input_count": len(inputs)},
                        handle,
                    )
            elif spec.get("kind") == "text":
                path.write_text(
                    "\\n".join(
                        str(item.get("sample") or item.get("filename") or "")
                        for item in inputs
                    ),
                    encoding="utf-8",
                )
            elif spec.get("kind") == "table" and file_format in {"csv", "tsv"}:
                delimiter = "\\t" if file_format == "tsv" else ","
                columns = spec.get("columns") or ["value"]
                with path.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(
                        handle, fieldnames=columns, delimiter=delimiter
                    )
                    writer.writeheader()
                    writer.writerow({column: "" for column in columns})
            else:
                path.write_text(
                    json.dumps(
                        _inlumen_default_json(
                            spec.get("schema") or {}, inputs, context
                        ),
                        indent=2,
                        sort_keys=True,
                    ) + "\\n",
                    encoding="utf-8",
                )
        outputs.append({
            **spec,
            "filename": filename,
            "path": str(path),
        })
    return outputs


def _inlumen_train_classical_ml(inputs, output_dir, specs, context):
    import importlib

    RandomForestClassifier = importlib.import_module(
        "sklearn.ensemble"
    ).RandomForestClassifier
    accuracy_score = importlib.import_module("sklearn.metrics").accuracy_score

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    tabular_input = next(
        (
            item for item in inputs
            if item.get("path")
            and str(item.get("format") or "").lower() in {"csv", "tsv"}
        ),
        None,
    )
    rows = []
    if tabular_input:
        source_path = Path(str(tabular_input["path"]))
        delimiter = "\t" if str(tabular_input.get("format")).lower() == "tsv" else ","
        with source_path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle, delimiter=delimiter))
    if not rows:
        raise ValueError("Classical model training requires at least one tabular input row.")

    target_candidates = (
        "target", "label", "outcome", "risk", "risk_label",
        "abnormal_condition", "status", "alert",
    )
    columns = list(rows[0])
    target_column = next(
        (column for column in target_candidates if column in columns),
        "derived_risk_label",
    )
    feature_columns = [
        column for column in columns
        if column != target_column
        and column.lower() not in {"id", "patient_id", "device_id", "timestamp"}
        and any(
            str(row.get(column) or "").strip().replace(".", "", 1).replace("-", "", 1).isdigit()
            for row in rows
        )
    ]
    if not feature_columns:
        feature_columns = [columns[0]]

    features = []
    for row in rows:
        values = []
        for column in feature_columns:
            try:
                values.append(float(row.get(column) or 0))
            except (TypeError, ValueError):
                values.append(float(len(str(row.get(column) or ""))))
        features.append(values)

    if target_column in columns:
        raw_targets = [str(row.get(target_column) or "unknown") for row in rows]
    else:
        pivot = sorted(values[0] for values in features)[len(features) // 2]
        raw_targets = ["high" if values[0] > pivot else "normal" for values in features]

    estimator = RandomForestClassifier(n_estimators=64, random_state=42)
    estimator.fit(features, raw_targets)
    predictions = estimator.predict(features)
    accuracy = float(accuracy_score(raw_targets, predictions))

    bundle = specs[0] if len(specs) == 1 and specs[0].get("representation") == "directory" else None
    if bundle:
        output_dir = output_dir / bundle["filename"]
        output_dir.mkdir(parents=True, exist_ok=True)
        specs = bundle.get("members", [])
    outputs = []
    for spec in specs:
        name = spec.get("name") or "output"
        file_format = str(spec.get("format") or "json").lower()
        filename = spec.get("filename") or f"{name}.{file_format}"
        path = output_dir / filename
        if spec.get("kind") == "model" or file_format in {"pickle", "pkl", "joblib"}:
            with path.open("wb") as handle:
                pickle.dump(
                    {
                        "estimator": estimator,
                        "feature_columns": feature_columns,
                        "target_column": target_column,
                    },
                    handle,
                )
        else:
            payload = _inlumen_default_json(spec.get("schema") or {}, inputs, context)
            payload.update({
                "metrics": {"accuracy": accuracy, "training_rows": len(rows)},
                "target_column": target_column,
                "feature_columns": feature_columns,
            })
            path.write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\\n",
                encoding="utf-8",
            )
        outputs.append({**spec, "filename": filename, "path": str(path)})
    return [{**bundle, "path": str(output_dir)}] if bundle else outputs
""".strip()
