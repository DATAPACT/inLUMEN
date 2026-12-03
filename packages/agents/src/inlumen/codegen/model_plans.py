"""Implementation plans as the code generator uses them.

An implementation plan (schema ``inlumen.implementation-plan@1``) says which
runtime a node uses and, for a model node, which pinned model. This module
holds the reviewed plans (faster-whisper speech recognition, RoBERTa
sentiment, classical scikit-learn training), :func:`resolve_implementation_plan`
to map a node to one of them, and the checks that
:mod:`inlumen.codegen.task_profiles` and :mod:`inlumen.codegen.trusted_adapters`
use on a resolved plan.

:mod:`inlumen.contracts.model_plans` holds a separate copy of the plans and of
the resolution, used by the contracts modules (for example when a step is
stored). The two copies differ in details (for example the
``resolution.source`` names and the handling of ``kind``).
"""
from __future__ import annotations

from typing import Any

from inlumen.contracts.declared_outputs import declares_model_output, with_declared_outputs

IMPLEMENTATION_PLAN_SCHEMA = "inlumen.implementation-plan@1"
QUALITY_POLICY_SCHEMA = "inlumen.quality-policy@1"
MODEL_ARTIFACT_POLICY_SCHEMA = "inlumen.model-artifact-policy@1"

# How a pinned model reaches a node: downloaded from Hugging Face before
# deployment, checked by a SHA-256 tree hash, and read at run time from
# INLUMEN_MODEL_ROOT with the network off.
LOCAL_MODEL_ARTIFACT_POLICY: dict[str, Any] = {
    "schema_version": MODEL_ARTIFACT_POLICY_SCHEMA,
    "acquisition": "deployment-preflight",
    "source": "huggingface",
    "runtime_access": "verified-local-only",
    "model_root_env": "INLUMEN_MODEL_ROOT",
    "integrity": "sha256-tree",
    "runtime_network": "disabled",
}

FASTER_WHISPER_PLAN: dict[str, Any] = {
    "schema_version": IMPLEMENTATION_PLAN_SCHEMA,
    "execution_profile": "trusted_heavy_model",
    "resource_class": "gpu_preferred",
    "task": "automatic-speech-recognition",
    "domain": "audio",
    "adapter_id": "faster-whisper",
    "adapter_version": "1",
    "framework": "ctranslate2",
    "model_id": "Systran/faster-whisper-large-v3",
    "model_revision": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
    "model_variants": {
        "accuracy": {
            "model_id": "Systran/faster-whisper-large-v3",
            "model_revision": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        },
        "balanced": {
            "model_id": "Systran/faster-whisper-medium",
            "model_revision": "08e178d48790749d25932bbc082711ddcfdfbc4f",
        },
        "fast": {
            "model_id": "Systran/faster-whisper-small",
            "model_revision": "536b0662742c02347bc0e980a01041f333bce120",
        },
        "fastest": {
            "model_id": "Systran/faster-whisper-tiny",
            "model_revision": "d90ca5fe260221311c53c58e660288d3deb8d356",
        },
    },
    "runtime_selection": {
        "default_profile": "auto",
        # Favour turnaround time; set INLUMEN_ASR_PROFILE to fast, balanced
        # or accuracy when transcript quality matters more than speed.
        "auto_profile_by_device": {
            "cpu": "fastest",
            "cuda": "fastest",
        },
    },
    "device": "auto",
    "precision": "auto",
    "artifact_policy": LOCAL_MODEL_ARTIFACT_POLICY,
    "required_packages": [
        "faster-whisper==1.2.1",
        "ctranslate2==4.8.1",
        "huggingface-hub==1.25.1",
    ],
    "inference_parameters": {
        "beam_size": 5,
        "word_timestamps": True,
        "vad_filter": True,
        "vad_parameters": {"min_silence_duration_ms": 500},
        "condition_on_previous_text": True,
        # Leaves CPU capacity for Dagster and the other pipeline services.
        # The trusted adapter reads INLUMEN_ASR_CPU_THREADS to override it
        # without a change to the pinned plan.
        "cpu_threads": 2,
        "num_workers": 1,
    },
    "quality_policy": {
        "schema_version": QUALITY_POLICY_SCHEMA,
        "fail_on_empty_transcript": True,
        "min_language_probability": 0.35,
        "min_average_log_probability": -1.5,
        "max_no_speech_probability": 0.85,
        "max_reference_wer": 0.35,
        "max_reference_cer": 0.25,
        "low_confidence_action": "warn",
    },
    "resolution": {
        "source": "codegen-trusted-adapter-registry",
        "status": "resolved",
    },
}

ROBERTA_SENTIMENT_PLAN: dict[str, Any] = {
    "schema_version": IMPLEMENTATION_PLAN_SCHEMA,
    "execution_profile": "trusted_heavy_model",
    "resource_class": "heavy_cpu_or_gpu",
    "task": "text-classification",
    "domain": "sentiment-analysis",
    "adapter_id": "transformers-roberta-sentiment",
    "adapter_version": "1",
    "framework": "transformers",
    "model_id": "cardiffnlp/twitter-roberta-base-sentiment-latest",
    "model_revision": "3216a57f2a0d9c45a2e6c20157c20c49fb4bf9c7",
    "device": "auto",
    "precision": "float32",
    "artifact_policy": LOCAL_MODEL_ARTIFACT_POLICY,
    "required_packages": [
        "transformers==5.14.1",
        "torch==2.13.0",
        "huggingface-hub==1.25.1",
    ],
    "inference_parameters": {
        "max_length": 512,
        "overlap_tokens": 64,
    },
    "quality_policy": {
        "schema_version": QUALITY_POLICY_SCHEMA,
        "min_top_class_probability": 0.45,
        "low_confidence_action": "warn",
    },
    "resolution": {
        "source": "codegen-trusted-adapter-registry",
        "status": "resolved",
    },
}

CLASSICAL_ML_PARAMETERS = frozenset({"random_state", "test_size"})

CLASSICAL_ML_PLAN: dict[str, Any] = {
    "schema_version": IMPLEMENTATION_PLAN_SCHEMA,
    "execution_profile": "classical_ml",
    "resource_class": "lightweight_cpu",
    "task": "supervised-learning",
    "domain": "tabular",
    "framework": "scikit-learn",
    "estimator_family": "auto",
    "selection_strategy": "cross_validation",
    "required_packages": [
        "scikit-learn>=1.4,<2",
        "pandas>=2,<3",
        "numpy>=1.26,<3",
        "joblib>=1.3,<2",
    ],
    # Empty unless the proposal sets random_state or test_size: a default number here
    # was read as the requirement (a stated 75/25 split became test_size 0.2).
    "inference_parameters": {},
    # The code generator reads the plan: the fallbacks are words, not parameters.
    "parameter_precedence": (
        "Use the split fraction, seed, estimator, hyperparameters and evaluation method "
        "stated in the task or node description. Only where it states none: hold out "
        "20% (test_size=0.2) with random_state=42. An A/B train/test split means "
        "test_size=B/100, for example 75/25 means test_size=0.25. estimator_family and "
        "selection_strategy are defaults too."
    ),
    "quality_policy": {
        "schema_version": QUALITY_POLICY_SCHEMA,
        "require_non_empty_training_data": True,
        "require_holdout_evaluation": True,
        "require_serialized_estimator": True,
    },
    "resolution": {
        "source": "codegen-routing-policy",
        "status": "resolved",
    },
}


def resolve_implementation_plan(
    plan: Any,
    *,
    label: str = "",
    description: str = "",
    ports: Any = None,
    trains_model: bool | None = None,
) -> dict[str, Any]:
    """Resolve a node's implementation plan, keeping its declared output contract.

    Whether the node trains a model follows from its declared outputs (an
    artifact or output port of kind model) when it declares any; `trains_model`
    states it outright. Only a node that declares nothing is judged by its words.

    A training node gets :data:`CLASSICAL_ML_PLAN`, unless its label or
    description asks for a heavy model (transformer, PyTorch, BERT, ...); then
    its proposal is kept. Otherwise the label (or, without one, the
    description) is checked in this order: a report gets an empty plan when its
    proposal names a reviewed adapter and keeps the proposal otherwise;
    sentiment gets :data:`ROBERTA_SENTIMENT_PLAN`; speech recognition gets
    :data:`FASTER_WHISPER_PLAN`. When none matches, the label together with
    the proposal's task, domain, adapter, framework and model id is checked
    for sentiment and speech recognition. Any other proposal is returned as a
    copy. The sentiment and speech plans keep the proposal's ``device`` (auto,
    cpu or cuda) and the ``inference_parameters`` they know; the classical
    plan keeps its task, domain, a known ``estimator_family`` and the
    ``inference_parameters`` it knows.
    """
    candidate = dict(plan) if isinstance(plan, dict) else {}
    if trains_model is None:
        trains_model = declares_model_output(candidate, ports)
    resolved = _resolve_plan(candidate, label=label, description=description,
                             trains_model=trains_model)
    return with_declared_outputs(resolved, candidate)


def _resolve_plan(
    plan: Any,
    *,
    label: str = "",
    description: str = "",
    trains_model: bool | None = None,
) -> dict[str, Any]:
    """Return a verified adapter plan when a supported task is recognized."""
    candidate = dict(plan) if isinstance(plan, dict) else {}
    node_text = " ".join((str(label or ""), str(description or ""))).lower()
    # A node label is the strongest statement of its responsibility. Downstream
    # labels such as "Transcription Sentiment Report" mention upstream work
    # without being transcription nodes themselves.
    responsibility_text = str(label or description or "").strip().lower()
    task_text = " ".join(
        str(value or "")
        for value in (
            label,
            candidate.get("task"),
            candidate.get("domain"),
            candidate.get("adapter_id"),
            candidate.get("framework"),
            candidate.get("model_id"),
        )
    ).lower()
    if (_is_classical_training_task(node_text) if trains_model is None else trains_model):
        if _explicit_heavy_model_request(node_text):
            return _proposed_custom_plan(candidate)
        return _resolve_classical_ml_plan(candidate)

    if _is_report_task(responsibility_text):
        return _without_mismatched_trusted_adapter(candidate)
    if _is_sentiment_task(responsibility_text):
        return _merge_runtime_preferences(ROBERTA_SENTIMENT_PLAN, candidate)
    if is_asr_task_text(responsibility_text):
        return _merge_runtime_preferences(FASTER_WHISPER_PLAN, candidate)

    # Labels can be intentionally generic. In that case an explicit model plan
    # may still provide enough information to select a reviewed adapter.
    if _is_sentiment_task(task_text):
        return _merge_runtime_preferences(ROBERTA_SENTIMENT_PLAN, candidate)
    if is_asr_task_text(task_text):
        return _merge_runtime_preferences(FASTER_WHISPER_PLAN, candidate)
    return _proposed_custom_plan(candidate)


def trusted_adapter_id(plan: Any) -> str:
    """The plan's adapter id when it is one of the two reviewed adapters, else "".

    The reviewed adapters are ``faster-whisper`` and
    ``transformers-roberta-sentiment``; the plan must also carry the
    implementation-plan schema version.
    """
    candidate = plan if isinstance(plan, dict) else {}
    adapter_id = str(candidate.get("adapter_id") or "").strip()
    if candidate.get("schema_version") != IMPLEMENTATION_PLAN_SCHEMA:
        return ""
    if adapter_id not in {"faster-whisper", "transformers-roberta-sentiment"}:
        return ""
    return adapter_id


def model_plan_requires_exact_model(plan: Any) -> bool:
    """Whether generated code must load exactly the plan's ``model_id``.

    True when the plan names a model and either uses a reviewed adapter or is
    a resolved ``trusted_heavy_model`` plan.
    """
    candidate = plan if isinstance(plan, dict) else {}
    model_id = str(candidate.get("model_id") or "").strip()
    if not model_id:
        return False
    if trusted_adapter_id(candidate):
        return True
    resolution = candidate.get("resolution")
    return bool(
        candidate.get("execution_profile") == "trusted_heavy_model"
        and isinstance(resolution, dict)
        and resolution.get("status") == "resolved"
    )


def _is_classical_training_task(text: str) -> bool:
    explicit_phrase = any(
        token in text
        for token in (
            "model training",
            "train model",
            "trains a ",
            "training a ",
            "classifier training",
            "regressor training",
            "fit a model",
            "fit the model",
        )
    )
    training_intent = any(token in text for token in ("train", "training", "fit"))
    learned_task = any(
        token in text
        for token in ("model", "classifier", "regressor", "prediction", "predictor")
    )
    return explicit_phrase or (training_intent and learned_task)


def _explicit_heavy_model_request(text: str) -> bool:
    return any(
        token in text
        for token in (
            "transformer",
            "neural network",
            "deep learning",
            "pytorch",
            "tensorflow",
            "fine-tun",
            "pretrained model",
            "pre-trained model",
            "bert",
        )
    )


def _resolve_classical_ml_plan(candidate: dict[str, Any]) -> dict[str, Any]:
    resolved = {key: _copy_value(value) for key, value in CLASSICAL_ML_PLAN.items()}
    for key in ("task", "domain"):
        value = str(candidate.get(key) or "").strip()
        if value:
            resolved[key] = value
    estimator_family = str(candidate.get("estimator_family") or "").strip().lower()
    if estimator_family in {
        "auto",
        "linear",
        "logistic_regression",
        "random_forest",
        "gradient_boosting",
    }:
        resolved["estimator_family"] = estimator_family
    configured = candidate.get("inference_parameters")
    if isinstance(configured, dict):
        supported = CLASSICAL_ML_PARAMETERS
        for key, value in configured.items():
            if key in supported:
                resolved["inference_parameters"][key] = _copy_value(value)
    proposed_model_id = str(candidate.get("model_id") or "").strip()
    if proposed_model_id:
        resolved["resolution"]["replaced_proposed_model_id"] = proposed_model_id
        resolved["resolution"]["reason"] = (
            "Training intent and structured-data contract default to classical ML."
        )
    return resolved


def _proposed_custom_plan(candidate: dict[str, Any]) -> dict[str, Any]:
    # Preserve unsupported/custom implementation payloads. They remain
    # advisory because only registry-resolved plans receive a trusted profile.
    return {key: _copy_value(value) for key, value in candidate.items()}


def is_asr_task_text(text: str) -> bool:
    """Recognize explicit ASR intent without matching every transcript consumer."""
    return any(
        token in text
        for token in (
            "speech-to-text",
            "speech to text",
            "automatic-speech-recognition",
            "automatic speech recognition",
            "whisper",
            "audio transcription",
            "speech transcription",
            "transcribe audio",
            "transcribe speech",
            "transcribe recording",
            "transcription model",
            "transcription inference",
        )
    )


def _is_sentiment_task(text: str) -> bool:
    return "sentiment" in text or "twitter-roberta-base-sentiment" in text


def _is_report_task(text: str) -> bool:
    return any(token in text for token in ("report", "result compilation"))


def _without_mismatched_trusted_adapter(candidate: dict[str, Any]) -> dict[str, Any]:
    """Drop a stale registry adapter attached to a non-model responsibility."""
    if (
        candidate.get("schema_version") == IMPLEMENTATION_PLAN_SCHEMA
        and str(candidate.get("adapter_id") or "")
        in {"faster-whisper", "transformers-roberta-sentiment"}
    ):
        return {}
    return _proposed_custom_plan(candidate)


def _merge_runtime_preferences(
    trusted: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    resolved = {key: _copy_value(value) for key, value in trusted.items()}
    if str(candidate.get("device") or "").lower() in {"auto", "cpu", "cuda"}:
        resolved["device"] = str(candidate["device"]).lower()
    configured = candidate.get("inference_parameters")
    if isinstance(configured, dict):
        supported = set(resolved["inference_parameters"])
        for key, value in configured.items():
            if key in supported:
                resolved["inference_parameters"][key] = _copy_value(value)
    return resolved


def _copy_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_value(item) for item in value]
    return value
