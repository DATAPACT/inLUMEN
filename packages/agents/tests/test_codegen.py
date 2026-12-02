"""inlumen.codegen without the codegen service: generate() with a scripted model."""

import asyncio
import json

import pytest

pytest.importorskip("pydantic", reason="needs the codegen extra")
pytest.importorskip("docker", reason="needs the codegen extra")

from inlumen.codegen.context import directory_sampler, pipeline_context  # noqa: E402
from inlumen.codegen.generator import deterministic_pipeline_payload  # noqa: E402
from inlumen.codegen.model import ModelReply  # noqa: E402
from inlumen.codegen.run import generate  # noqa: E402
from inlumen.codegen.sandbox import (  # noqa: E402
    DockerSandbox,
    NoSandbox,
    docker_validation_enabled,
    thread_limit_environment,
    use_sandbox,
)


def _graph(files=()):
    def node(flow_id, kind, label, description, **extra):
        return {"id": flow_id, "data": {"type": kind, "label": label, "description": description, **extra}}

    return {
        "nodes": [
            node("1", "source", "Orders", "Order table", files=list(files)),
            node("2", "task", "Total", "Sum the amount column"),
            node("3", "destination", "Report", "CSV with the total"),
        ],
        "edges": [
            {"id": "e1", "source": "1", "target": "2"},
            {"id": "e2", "source": "2", "target": "3"},
        ],
        "pipeline": {"name": "Orders"},
    }


class Scripted:
    """Answers each request with the next reply; a callable gets the parsed prompt."""

    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.operations = []

    async def complete(self, *, system_prompt, user_prompt, json_output, max_tokens):
        prompt = json.loads(user_prompt)
        self.operations.append(prompt["operation"])
        reply = self.replies.pop(0)
        content = reply(prompt) if callable(reply) else reply
        return ModelReply(content=json.dumps(content), usage={"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.01})


def _valid(prompt):
    return deterministic_pipeline_payload(prompt["pipeline_plan"])


def test_generate_returns_one_task_package_per_step(tmp_path):
    model = Scripted(_valid)
    events = []
    result = asyncio.run(generate(_graph(), model=model, events=events.append))

    assert result.accepted, result.validation
    assert model.operations == ["generate_canonical_pipeline"]
    assert sorted(result.packages) == ["1", "2", "3"]
    assert "main.py" in result.packages["2"] and "inlumen.task.json" in result.packages["2"]
    assert result.usage == {"requests": 1, "prompt_tokens": 100, "completion_tokens": 20, "cost_usd": 0.01}
    assert events == result.requests and events[0]["model"] == "scripted"
    written = result.write_packages(tmp_path)
    assert (tmp_path / "2" / "main.py") in written


def test_runtime_constraints_reach_the_generator(monkeypatch):
    import inlumen.codegen.run as run_module

    seen = []
    real = run_module.generate_pipeline_script_bundles

    async def capture(request, **kwargs):
        seen.append(request.context.runtime_constraints)
        return await real(request, **kwargs)

    monkeypatch.setattr(run_module, "generate_pipeline_script_bundles", capture)
    runtime = {"allowed_packages": ["pandas"], "network_allowed": False}
    result = asyncio.run(generate(_graph(), model=Scripted(_valid), runtime=runtime))
    assert result.accepted, result.validation
    assert seen[0].allowed_packages == ["pandas"] and seen[0].network_allowed is False


def test_an_invalid_draft_is_repaired():
    model = Scripted({"nodes": "not a list"}, _valid)
    result = asyncio.run(generate(_graph(), model=model))
    assert result.accepted, result.validation
    assert model.operations == ["generate_canonical_pipeline", "repair_canonical_pipeline"]


def test_no_deterministic_fallback_unless_asked():
    def broken(_prompt):
        return {"nodes": "not a list"}

    result = asyncio.run(generate(_graph(), model=Scripted(broken, broken, broken), options={"repair_attempts": 2}))
    assert not result.accepted
    assert not any("deterministic fallback" in w for w in result.validation["warnings"])


def test_directory_sampler_describes_attached_files(tmp_path):
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "orders.csv").write_text("id,amount\n1,9.5\n2,3\n", encoding="utf-8")
    context = pipeline_context(_graph(["orders.csv"]), sample=directory_sampler(tmp_path))
    entry = context["graph"]["nodes"][0]["files"][0]
    assert entry["bucket"] == "files-step-id-1"
    assert entry["columns"] == ["id", "amount"]
    assert entry["sample"]["rows"][1] == {"id": "2", "amount": "3"}


def test_directory_sampler_gives_the_sample_run_the_whole_file(tmp_path):
    from inlumen.codegen.llm import without_validation_bytes
    from inlumen.codegen.sandbox import write_sample_inputs
    from inlumen.codegen.schemas import FileDescriptor

    content = "id,amount\n" + "".join(f"{n},{n}.5\n" for n in range(40))
    (tmp_path / "orders.csv").write_text(content, encoding="utf-8")

    def entry(**options):
        context = pipeline_context(_graph(["orders.csv"]), sample=directory_sampler(tmp_path, **options))
        return context["graph"]["nodes"][0]["files"][0]

    whole = entry()
    assert len(whole["sample"]["rows"]) == 10
    assert "content_base64" not in json.dumps(without_validation_bytes(whole))
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    write_sample_inputs(inputs / "input_manifest.json", inputs, [FileDescriptor(**{
        key: value for key, value in whole.items() if key in FileDescriptor.model_fields})])
    assert (inputs / "orders.csv").read_text(encoding="utf-8") == content

    assert "content_base64" not in entry(whole_files=False)["sample"]
    assert "content_base64" not in entry(binary_max_bytes=20)["sample"]


def test_the_sandbox_is_chosen_per_run(monkeypatch):
    monkeypatch.setenv("CODEGEN_DOCKER_VALIDATION_ENABLED", "true")
    with use_sandbox(NoSandbox()):
        assert not docker_validation_enabled()
    assert docker_validation_enabled()
    monkeypatch.delenv("CODEGEN_DOCKER_VALIDATION_ENABLED")
    with use_sandbox(DockerSandbox()):
        assert docker_validation_enabled()


def test_options_objects_keep_the_app_defaults(monkeypatch):
    import inlumen.codegen.run as run_module
    from inlumen.codegen.schemas import GenerationOptions

    seen = []
    real = run_module.generate_pipeline_script_bundles

    async def capture(request, **kwargs):
        seen.append(request.options)
        return await real(request, **kwargs)

    monkeypatch.setattr(run_module, "generate_pipeline_script_bundles", capture)
    monkeypatch.setenv("CODEGEN_ALLOW_DETERMINISTIC_FALLBACK", "true")
    asyncio.run(generate(_graph(), model=Scripted(_valid), options=GenerationOptions(repair_attempts=3)))
    options = seen[0]
    assert options.repair_attempts == 3
    assert options.validation_mode == "pipeline_sample" and options.allow_deterministic_fallback is False


def test_an_http_model_without_a_key_fails_clearly():
    from inlumen.codegen.llm import LLMGenerationError
    from inlumen.codegen.run import http_model

    with pytest.raises(LLMGenerationError, match="API key is missing"):
        asyncio.run(generate(_graph(), model=http_model("m", base_url="http://127.0.0.1:9/v1", api_key="")))


def test_step_folders_are_found_whatever_their_case(tmp_path):
    (tmp_path / "LoadOrders").mkdir()
    (tmp_path / "LoadOrders" / "orders.csv").write_text("id\n1\n", encoding="utf-8")
    graph = {"nodes": [{"id": "LoadOrders", "data": {"type": "source", "label": "Orders", "files": ["orders.csv"]}}],
             "edges": []}
    entry = pipeline_context(graph, sample=directory_sampler(tmp_path))["graph"]["nodes"][0]["files"][0]
    assert entry["columns"] == ["id"]


def test_generation_refuses_an_interpreter_that_breaks_3_11_code(monkeypatch):
    import inlumen.codegen.run as run_module

    assert run_module.unparse_is_portable()  # this test interpreter is fine
    monkeypatch.setattr(run_module, "unparse_is_portable", lambda: False)
    with pytest.raises(RuntimeError, match="Python 3.11 runtime cannot parse"):
        asyncio.run(generate(_graph(), model=Scripted(_valid)))


def test_sandbox_caps_numeric_thread_pools_at_its_cpus():
    # numpy's OpenBLAS sizes its pool from the host's CPUs (64 threads on a 72-CPU host),
    # which exceeds the sandbox's process limit unless capped.
    env = thread_limit_environment(2)
    assert env["OPENBLAS_NUM_THREADS"] == "2"
    assert env["OMP_NUM_THREADS"] == env["MKL_NUM_THREADS"] == env["NUMEXPR_NUM_THREADS"] == "2"
    assert thread_limit_environment(0.5)["OPENBLAS_NUM_THREADS"] == "1"


def test_a_failed_run_reports_the_end_of_its_log():
    from inlumen.codegen.sandbox import log_tail

    logs = ("pip output\n" * 500 + "KeyError: 'amount'").encode()
    excerpt = log_tail(logs, 200)
    assert excerpt.endswith("KeyError: 'amount'") and excerpt.startswith("[earlier output omitted]")
    assert log_tail(b"short", 200) == "short"


class Raw:
    """Answers each request with the next (content, finish_reason) pair."""

    name = "raw"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    async def complete(self, *, system_prompt, user_prompt, json_output, max_tokens):
        self.requests.append({"system_prompt": system_prompt, "max_tokens": max_tokens})
        content, finish_reason = self.replies.pop(0)
        return ModelReply(content=content, finish_reason=finish_reason)


def _ask(model):
    from inlumen.codegen.llm import generate_json
    from inlumen.codegen.model import use_model

    async def run():
        with use_model(model):
            return await generate_json(None, system_prompt="JSON", user_prompt="{}")

    return asyncio.run(run())


def test_a_cut_off_reply_is_requested_again_with_a_higher_limit():
    model = Raw(('{"pipeline_py": "def a(', "length"), ('{"ok": true}', "stop"))
    assert _ask(model) == {"ok": True}
    assert [item["max_tokens"] for item in model.requests] == [16384, 32768]


def test_a_reply_that_is_not_json_is_requested_again_with_the_error():
    model = Raw(("Sure! Here is the code", "stop"), ('{"ok": true}', "stop"))
    assert _ask(model) == {"ok": True}
    assert "invalid JSON" in model.requests[1]["system_prompt"]
    assert model.requests[0]["system_prompt"] == "JSON"


def test_a_reply_that_stays_unusable_fails_after_one_retry():
    from inlumen.codegen.llm import LLMGenerationError

    model = Raw(("{", "length"), ("{", "length"))
    with pytest.raises(LLMGenerationError, match="cut off"):
        _ask(model)
    assert len(model.requests) == 2


def _task_function(source, name):
    import ast

    tree = ast.parse(source)
    node = next(item for item in tree.body if getattr(item, "name", "") == name)
    return ast.get_source_segment(source, node)


def _break_task(prompt):
    """A valid draft whose task function (step 2) has the wrong signature."""
    payload = _valid(prompt)
    name = next(n["function_name"] for n in prompt["pipeline_plan"]["nodes"] if n["flow_id"] == "2")
    good = _task_function(payload["pipeline_py"], name)
    bad = good.replace("(inputs, output_dir, context)", "(inputs, output_dir)", 1)
    assert bad != good
    return {**payload, "pipeline_py": payload["pipeline_py"].replace(good, bad)}, name, good


def test_only_the_failing_step_is_repaired():
    seen = {}

    def repair(prompt):
        seen.update(prompt)
        name = prompt["repair_functions"][0]
        _payload, _name, good = _break_task({"pipeline_plan": prompt["pipeline_plan"]})
        return {"functions": {name: good}, "helpers_py": "", "requirements": [], "notes": []}

    model = Scripted(lambda prompt: _break_task(prompt)[0], repair)
    result = asyncio.run(generate(_graph(), model=model))
    assert result.accepted, result.validation
    assert model.operations == ["generate_canonical_pipeline", "repair_pipeline_nodes"]
    assert seen["repair_flow_ids"] == ["2"] and len(seen["repair_functions"]) == 1


def test_an_unusable_step_repair_falls_back_to_the_whole_pipeline():
    model = Scripted(lambda prompt: _break_task(prompt)[0], {"functions": {}}, _valid)
    result = asyncio.run(generate(_graph(), model=model))
    assert result.accepted, result.validation
    assert model.operations == [
        "generate_canonical_pipeline", "repair_pipeline_nodes", "repair_canonical_pipeline",
    ]


def test_replacing_a_function_keeps_the_rest_and_rejects_name_clashes():
    from inlumen.codegen.pipeline_compiler import PipelineCompilerError, replace_node_functions

    source = "import os\n\nLIMIT = 3\n\n\ndef a(x):\n    return 1\n\n\ndef b(x):\n    return 2  # kept\n"
    out = replace_node_functions(source, {"a": "def a(x):\n    return helper(x)"}, "def helper(x):\n    return x")
    assert "return 2  # kept" in out and out.index("def helper") < out.index("def a(x)")
    compile(out, "pipeline.py", "exec")
    with pytest.raises(PipelineCompilerError, match="redefines"):
        replace_node_functions(source, {"a": "def a(x):\n    return 1"}, "LIMIT = 9")
    with pytest.raises(PipelineCompilerError, match="exactly one definition"):
        replace_node_functions(source, {"a": "def c(x):\n    return 1"})


class Text:
    """Like Scripted, but each reply is the reply text itself."""

    name = "text"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []
        self.requests = []

    async def complete(self, *, system_prompt, user_prompt, json_output, max_tokens):
        prompt = json.loads(user_prompt)
        self.prompts.append(prompt)
        self.requests.append({"system_prompt": system_prompt, "json_output": json_output})
        reply = self.replies.pop(0)
        return ModelReply(content=reply(prompt) if callable(reply) else reply)


def _blocks(meta, code):
    return f"Here it is.\n```json\n{json.dumps(meta)}\n```\n\n```python\n{code}\n```\n"


def _valid_blocks(prompt):
    payload = _valid(prompt)
    return _blocks({"requirements": payload["requirements"], "notes": []}, payload["pipeline_py"])


def test_code_can_be_returned_outside_json():
    model = Text(_valid_blocks)
    result = asyncio.run(generate(_graph(), model=model, options={"reply_format": "code_block"}))
    assert result.accepted, result.validation
    assert model.requests[0]["json_output"] is False
    assert "```python block" in model.requests[0]["system_prompt"]
    assert "exactly one JSON object" not in model.requests[0]["system_prompt"]


def test_a_code_block_step_repair_returns_only_the_function():
    def broken(prompt):
        payload, _name, _good = _break_task(prompt)
        return _blocks({"requirements": []}, payload["pipeline_py"])

    def repair(prompt):
        _payload, _name, good = _break_task({"pipeline_plan": prompt["pipeline_plan"]})
        return _blocks({"requirements": []}, "import json\n\n\n" + good)

    model = Text(broken, repair)
    result = asyncio.run(generate(_graph(), model=model, options={"reply_format": "code_block"}))
    assert result.accepted, result.validation
    assert [p["operation"] for p in model.prompts] == ["generate_canonical_pipeline", "repair_pipeline_nodes"]
    # The system prompt is the same for the draft and the repair.
    assert model.requests[0]["system_prompt"] == model.requests[1]["system_prompt"]


def test_a_repair_is_told_about_earlier_attempts_after_the_stable_prefix():
    def broken(_prompt):
        return {"nodes": "not a list"}

    model = Text(*[lambda prompt: json.dumps(broken(prompt))] * 3)
    asyncio.run(generate(_graph(), model=model, options={"repair_attempts": 2}))
    first, second, third = model.prompts
    assert all(list(prompt)[:2] == ["pipeline_plan", "user_instruction"] for prompt in model.prompts)
    assert first["pipeline_plan"] == third["pipeline_plan"]
    assert "earlier_attempts" not in second
    assert [item["attempt"] for item in third["earlier_attempts"]] == [1]
    assert third["earlier_attempts"][0]["validation_errors"]


def _node_draft(context):
    """A valid draft for one node; a destination declares no output."""
    from inlumen.codegen.generator import fallback_script_payload
    from inlumen.codegen.schemas import GenerateNodeScriptRequest

    request = GenerateNodeScriptRequest.model_validate({"context": context})
    payload = fallback_script_payload(request)
    if not request.context.expected_outputs:
        payload["outputs"] = []
    return request.context.target_node.flow_id, payload


def _node_drafts(prompt, skip=()):
    drafts = {}
    for node in prompt["nodes"]:
        context = dict(node)
        context["graph"] = {**prompt["graph"], "upstream_nodes": context.pop("upstream_nodes"),
                            "downstream_nodes": context.pop("downstream_nodes")}
        context["pipeline"] = {**prompt["pipeline"], **context["pipeline"]}
        flow_id, payload = _node_draft(context)
        if flow_id not in skip:
            drafts[flow_id] = payload
    return {"nodes": drafts}


def _two_task_graph():
    graph = _graph()
    graph["nodes"].insert(2, {"id": "2b", "data": {"type": "task", "label": "Round", "description": "Round the total"}})
    graph["edges"] = [{"id": "e1", "source": "1", "target": "2"}, {"id": "e2", "source": "2", "target": "2b"},
                      {"id": "e3", "source": "2b", "target": "3"}]
    return graph


def _node_first(model, **options):
    options = {"generation_strategy": "node_first", "validation_mode": "static", **options}
    return asyncio.run(generate(_two_task_graph(), model=model, options=options))


def test_node_first_drafts_every_step_in_one_request():
    asked = []

    def drafts(prompt):
        asked.extend(node["target_node"]["flow_id"] for node in prompt["nodes"])
        return _node_drafts(prompt)

    model = Scripted(drafts)
    result = _node_first(model)
    assert result.accepted, result.validation
    assert model.operations == ["generate_node_runtimes"]
    assert sorted(result.packages) == ["1", "2", "2b", "3"]
    # The source and the destination are compiler-owned, as in whole-pipeline generation.
    assert asked == ["2", "2b"]
    assert "Compiler-owned boundary adapter." in result.packages["1"]["node-manifest.json"]


def test_a_step_missing_from_the_batch_is_generated_on_its_own():
    def one(prompt):
        return _node_draft(prompt["context"])[1]

    model = Scripted(lambda prompt: _node_drafts(prompt, skip={"2"}), one)
    result = _node_first(model)
    assert result.accepted, result.validation
    assert model.operations == ["generate_node_runtimes", "generate_node_runtime"]


def test_node_first_can_still_ask_once_per_step():
    def one(prompt):
        return _node_draft(prompt["context"])[1]

    model = Scripted(one, one)
    result = _node_first(model, batch_node_drafts=False)
    assert result.accepted, result.validation
    assert model.operations == ["generate_node_runtime"] * 2


def test_a_batch_of_code_blocks_is_split_by_node_heading():
    from inlumen.codegen.llm import _node_batch_from_code_reply

    reply = ('```json\n{"nodes": {"2": {"requirements": ["pandas"]}}}\n```\n'
             "## node 2\n```python\nprint('two')\n```\n\n### node: 3\n```py\nprint('3')\n```\n")
    nodes = _node_batch_from_code_reply(reply)["nodes"]
    assert nodes == {"2": {"requirements": ["pandas"], "main_py": "print('two')\n"},
                     "3": {"main_py": "print('3')\n"}}


def test_a_malformed_output_declaration_is_an_error_not_a_crash():
    from inlumen.codegen.generator import declared_outputs

    outputs, errors = declared_outputs({"outputs": [
        {"filename": "report.csv"},  # no name, no kind
        {"name": "report", "kind": "table", "format": "csv", "filename": "report.csv"},
    ]})
    assert [item.name for item in outputs] == ["report"]
    assert len(errors) == 1 and "outputs[0] is not a valid artifact declaration" in errors[0]


def test_a_returned_path_to_the_declared_file_is_accepted(tmp_path):
    from inlumen.contracts.artifact_runtime import ArtifactContractError, validate_result

    (tmp_path / "totals.csv").write_text("customer,total\nann,15\n")
    declared = [{"name": "totals", "kind": "table", "format": "csv", "filename": "totals.csv"}]
    returned = {"name": "totals", "filename": str(tmp_path / "totals.csv")}
    assert validate_result(tmp_path, declared, [returned])
    with pytest.raises(ArtifactContractError):
        validate_result(tmp_path, declared, [{"name": "totals", "filename": str(tmp_path / "other.csv")}])


def test_outputs_are_handed_on_without_an_output_manifest(tmp_path):
    from inlumen.codegen.sandbox import output_descriptors_from_manifest
    from inlumen.codegen.schemas import ExpectedArtifact

    (tmp_path / "totals.csv").write_text("customer,total\nann,15\n")
    declared = [
        ExpectedArtifact(name="totals", kind="table", format="csv", filename="totals.csv"),
        ExpectedArtifact(name="absent", kind="json", format="json", filename="absent.json"),
    ]
    found = output_descriptors_from_manifest(tmp_path / "runtime" / "outputs.json", tmp_path, declared)
    assert [(item.filename, item.kind, item.columns) for item in found] == [("totals.csv", "table", ["customer", "total"])]
    # A destination declares nothing and hands nothing on.
    assert output_descriptors_from_manifest(tmp_path / "runtime" / "outputs.json", tmp_path, []) == []


def test_the_node_prompt_says_how_to_read_the_input_manifest():
    from inlumen.codegen.llm import NODE_CODE_SYSTEM_PROMPT, NODE_SYSTEM_PROMPT

    for prompt in (NODE_SYSTEM_PROMPT, NODE_CODE_SYSTEM_PROMPT):
        assert 'open(os.environ["INLUMEN_INPUT_MANIFEST"])' in prompt
        assert "No output manifest is required" in prompt


def test_repair_helpers_get_their_imports_first():
    from inlumen.codegen.pipeline_compiler import replace_node_functions

    source = "import math\n\n\ndef node_a(inputs, output_dir, context):\n    return []\n"
    helpers = "def _read(path) -> pd.DataFrame:\n    return pd.read_csv(path)\n\nimport pandas as pd\n"
    patched = replace_node_functions(
        source, {"node_a": "def node_a(inputs, output_dir, context):\n    return [_read]\n"}, helpers)
    assert patched.startswith("import pandas as pd\nimport math\n")
    compile(patched, "pipeline.py", "exec")
    kept = replace_node_functions(
        '"""Doc."""\nfrom __future__ import annotations\n' + source,
        {"node_a": "def node_a(inputs, output_dir, context):\n    return []\n"}, "import os")
    assert kept.splitlines()[:3] == ['"""Doc."""', "from __future__ import annotations", "import os"]


def test_a_step_repair_request_holds_only_what_the_step_needs():
    seen = {}

    def repair(prompt):
        seen.update(prompt)
        name = prompt["repair_functions"][0]
        good = _break_task({"pipeline_plan": prompt["pipeline_plan"]})[2]
        return {"functions": {name: good}, "helpers_py": "", "requirements": [], "notes": []}

    first = {}

    def draft(prompt):
        first.update(prompt)
        return _break_task(prompt)[0]

    result = asyncio.run(generate(_graph(), model=Scripted(draft, repair)))
    assert result.accepted, result.validation
    full = {node["flow_id"]: node for node in first["pipeline_plan"]["nodes"]}
    sent = {node["flow_id"]: node for node in seen["pipeline_plan"]["nodes"]}
    assert sent["2"] == full["2"]
    other = next(flow_id for flow_id in sent if flow_id not in {"2", *full["2"]["parents"]})
    assert set(sent[other]) == {"flow_id", "function_name", "parents", "children", "outputs"}
    assert "edges" not in seen["pipeline_plan"]
    assert "..." in seen["previous_pipeline_py"]
    assert f"def {full[other]['function_name']}(" in seen["previous_pipeline_py"]
    assert len(json.dumps(seen)) < len(json.dumps(first)) + len(seen["previous_pipeline_py"])


def test_outlining_a_module_keeps_helpers_and_hides_other_steps():
    from inlumen.codegen.pipeline_compiler import outline_module

    source = (
        "import os\n\n\ndef _helper(x):\n    return x\n\n\n"
        "def node_a(inputs, output_dir, context):\n    secret = 1\n    return [secret]\n\n\n"
        "def node_b(inputs, output_dir, context):\n    return _helper([])\n"
    )
    outline = outline_module(source, {"node_b"}, {"node_a", "node_b"})
    assert "secret" not in outline and "def node_a(inputs, output_dir, context):" in outline
    assert "return _helper([])" in outline and "def _helper(x):\n    return x" in outline
    compile(outline, "pipeline.py", "exec")


def test_a_step_repair_may_also_replace_a_feeding_step():
    from inlumen.codegen.generator import apply_node_repair

    payload = {"pipeline_py": "def a(x):\n    return 1\n\n\ndef b(x):\n    return 2\n\n\ndef c(x):\n    return 3\n"}
    both = apply_node_repair(
        payload, {"functions": {"b": "def b(x):\n    return 20", "a": "def a(x):\n    return 10"}}, ["b"], ["a"])
    assert "return 10" in both["pipeline_py"] and "return 20" in both["pipeline_py"]
    one = apply_node_repair(payload, {"functions": {"b": "def b(x):\n    return 20"}}, ["b"], ["a"])
    assert "return 1\n" in one["pipeline_py"] and "return 3" in one["pipeline_py"]
    blocks = apply_node_repair(
        payload, {"functions_py": "def a(x):\n    return 10\n\n\ndef b(x):\n    return 20\n"}, ["b"], ["a"])
    assert blocks["pipeline_py"] == both["pipeline_py"]


def test_a_failed_run_describes_the_files_the_step_received(tmp_path):
    from inlumen.codegen.sandbox import describe_received_files, pipeline_failure_evidence

    received = tmp_path / ".inputs" / "train"
    received.mkdir(parents=True)
    (received / "features.csv").write_text("id,score\n1,0.5\n2,0.7\n3,0.9\n", encoding="utf-8")
    (received / "report.json").write_text('{"rows": 3, "ok": true}', encoding="utf-8")
    (received / "input_manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / ".runtime").mkdir()
    (tmp_path / ".runtime" / "clean.json").write_text("{}", encoding="utf-8")
    table, report = describe_received_files(received)
    assert table == {"filename": "features.csv", "size_bytes": 27, "columns": ["id", "score"],
                     "first_rows": [["1", "0.5"], ["2", "0.7"]], "row_count": 3}
    assert report["keys"] == ["ok", "rows"]
    plan = {"nodes": [{"flow_id": "clean"}, {"flow_id": "train"}]}
    logs = b"KeyError: 'label'\nNode train: the step's program exited with status 1. Its error is printed above.\n"
    evidence = pipeline_failure_evidence(logs, plan, tmp_path)
    assert evidence["failed_node"] == "train" and evidence["completed_nodes"] == ["clean"]
    assert evidence["received_files"][0]["columns"] == ["id", "score"]
    assert pipeline_failure_evidence(b"Traceback", plan, tmp_path) == {}


def test_what_a_failed_run_observed_reaches_the_repair_but_not_the_stored_report():
    from inlumen.codegen.llm import _observed
    from inlumen.codegen.schemas import ValidationReport

    report = ValidationReport(status="invalid", errors=["boom"], evidence={"failed_node": "2"})
    assert _observed(report) == {"observed": {"failed_node": "2"}}
    assert "evidence" not in report.model_dump() and _observed(ValidationReport(status="valid")) == {}


def test_only_repairs_without_progress_count_against_the_limit():
    from inlumen.codegen.generator import repair_front
    from inlumen.codegen.schemas import ValidationReport

    plan = {"nodes": [{"flow_id": flow_id, "function_name": "node_" + flow_id} for flow_id in "abc"]}
    stuck = ValidationReport(status="invalid", errors=["Node b: failed"])
    assert repair_front(stuck, plan) == 1
    moved = ValidationReport(status="invalid", errors=["Traceback"], evidence={"failed_node": "c"})
    assert repair_front(moved, plan) == 2
    assert repair_front(ValidationReport(status="invalid", errors=["bad JSON"]), plan) == -1


def test_a_wrong_number_of_returned_outputs_says_what_was_returned(tmp_path):
    from inlumen.contracts.artifact_runtime import ArtifactContractError, validate_result

    declared = [{"name": "total", "filename": "total.csv", "kind": "table", "format": "csv"}]
    returned = [{"filename": "total.csv"}, {"filename": "notes.json"}]
    with pytest.raises(ArtifactContractError) as error:
        validate_result(tmp_path, declared, returned)
    assert "['total.csv']" in str(error.value) and "2 descriptor(s): ['total.csv', 'notes.json']" in str(error.value)
    with pytest.raises(ArtifactContractError, match="a dict, not a list"):
        validate_result(tmp_path, declared, {"filename": "total.csv"})


def test_each_untyped_output_port_feeds_its_own_edge(tmp_path):
    """A task with two generic output ports and no declared artifacts plans one
    artifact per port, and each edge reads the artifact of its own port."""
    def node(flow_id, kind, label, description, **extra):
        return {"id": flow_id, "data": {"type": kind, "label": label, "description": description, **extra}}

    two_ports = {"inputs": [{"id": "in"}], "outputs": [{"id": "out_a"}, {"id": "out_b"}]}
    two_inputs = {"inputs": [{"id": "in_a"}, {"id": "in_b"}], "outputs": [{"id": "out"}]}
    graph = {
        "nodes": [
            node("1", "source", "Orders", "Order table"),
            node("2", "task", "Split Orders", "Split the orders in two parts", ports=two_ports),
            node("3", "task", "Compare Parts", "Compare the two parts", ports=two_inputs),
            node("4", "destination", "Report", "CSV with the comparison"),
        ],
        "edges": [
            {"id": "e1", "source": "1", "target": "2", "targetHandle": "in"},
            {"id": "e2", "source": "2", "target": "3", "sourceHandle": "out_a", "targetHandle": "in_a"},
            {"id": "e3", "source": "2", "target": "3", "sourceHandle": "out_b", "targetHandle": "in_b"},
            {"id": "e4", "source": "3", "target": "4"},
        ],
        "pipeline": {"name": "Orders"},
    }
    plans = []

    def capture(prompt):
        plans.append(prompt["pipeline_plan"])
        return _valid(prompt)

    result = asyncio.run(generate(graph, model=Scripted(capture)))
    split = next(n for n in plans[0]["nodes"] if n["flow_id"] == "2")
    ports = [output["port"] for output in split["outputs"]]
    filenames = [output["filename"] for output in split["outputs"]]
    assert ports == ["out_a", "out_b"] and len(set(filenames)) == 2
    compare = next(n for n in plans[0]["nodes"] if n["flow_id"] == "3")
    bound = {item["target_port"]: (item["source_port"], item["filename"]) for item in compare["inputs"]}
    assert bound["in_a"][0] == "out_a" and bound["in_b"][0] == "out_b"
    assert bound["in_a"][1] != bound["in_b"][1]
    assert result.accepted, result.validation
