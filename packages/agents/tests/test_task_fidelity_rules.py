from inlumen.codegen import llm
from inlumen.codegen.model_plans import CLASSICAL_ML_PLAN, resolve_implementation_plan


def test_every_codegen_system_prompt_has_the_task_fidelity_rules():
    for prompt in (llm.NODE_SYSTEM_PROMPT, llm.NODE_CODE_SYSTEM_PROMPT,
                   llm.PIPELINE_SYSTEM_PROMPT, llm.PIPELINE_CODE_SYSTEM_PROMPT):
        assert llm.TASK_FIDELITY_RULES in prompt


def test_the_classical_plan_marks_its_parameters_as_defaults():
    plan = resolve_implementation_plan({}, label="Train model", trains_model=True)
    # No default number the code generator could take for the task's own value.
    assert plan["inference_parameters"] == {} == CLASSICAL_ML_PLAN["inference_parameters"]
    assert "75/25 means test_size=0.25" in plan["parameter_precedence"]
    # A proposal's own split is kept.
    proposed = resolve_implementation_plan({"inference_parameters": {"test_size": 0.25, "x": 1}},
                                           label="Train model", trains_model=True)
    assert proposed["inference_parameters"] == {"test_size": 0.25}
