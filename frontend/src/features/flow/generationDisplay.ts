import type { PipelineGenerationJob, PipelineScriptGenerationMode } from '@/features/flow/flowPersistence';

export const modeToGenerationOptions = (
  mode: PipelineScriptGenerationMode,
  hasInputFiles: boolean,
) => {
  if (mode === "draft") {
    return {
      mode,
      includeSampleData: false,
      validationMode: "static" as const,
      generationStrategy: "single_pass" as const,
      allowDeterministicFallback: false,
      repairAttempts: 0,
    };
  }
  return {
    mode,
    includeSampleData: hasInputFiles,
    validationMode: "pipeline_sample" as const,
    generationStrategy: "single_pass" as const,
    allowDeterministicFallback: false,
    repairAttempts: 4,
  };
};

export const generationFailureMessage = (job: PipelineGenerationJob) => {
  const runError = Array.isArray(job.generation_run?.errors)
    ? job.generation_run?.errors.find((item) => typeof item === "string")
    : undefined;
  return (
    job.error ||
    runError ||
    job.persistence?.reason ||
    "Pipeline script generation did not complete successfully."
  );
};

export const failedGenerationStep = (job: PipelineGenerationJob | null) => {
  const steps = job?.generation_run?.steps || [];
  const failed = steps.filter((step) =>
    ["invalid", "failed"].includes(String(step.status || "").toLowerCase()),
  );
  return failed.length === 1 ? failed[0] : undefined;
};

export const generationStageLabel = (stage: unknown) => {
  const key = String(stage || "pending").toLowerCase();
  const labels: Record<string, string> = {
    pending: "waiting",
    preparing_nodes: "preparing nodes",
    generating: "generating node code",
    static_validation: "running static validation",
    replaying: "replaying validated package",
    pipeline_planning: "planning pipeline",
    pipeline_generation: "generating canonical pipeline",
    pipeline_validation: "validating canonical pipeline",
    pipeline_repair: "repairing canonical pipeline",
    dependency_validation: "validating dependencies",
    dependency_installation: "installing dependencies",
    sandbox_execution: "executing sample in sandbox",
    node_compilation: "extracting independent nodes",
    compiled_independent_bundle: "complete",
    reused_validated_bundle: "reused validated package",
    validated_cache_hit: "reused validated result",
    complete: "complete",
    cancelled: "cancelled",
  };
  return labels[key] || key.replace(/_/g, " ");
};

export const generationStatusLabel = (status: unknown) => {
  const key = String(status || "running").toLowerCase();
  return {
    queued: "Queued",
    running: "In progress",
    valid: "Validated",
    invalid: "Validation failed",
    failed: "Failed",
    cancelled: "Stopped",
  }[key] || key.replace(/_/g, " ");
};

export const formatGenerationCost = (cost: number | null | undefined) => {
  if (typeof cost !== "number" || !Number.isFinite(cost)) return "Not reported";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: cost > 0 && cost < 0.01 ? 4 : 2,
    maximumFractionDigits: cost > 0 && cost < 0.0001 ? 8 : cost > 0 && cost < 0.01 ? 6 : 2,
  }).format(cost);
};

export const formatGenerationTokens = (tokens: number | null | undefined) => {
  if (typeof tokens !== "number" || !Number.isFinite(tokens)) return "Not reported";
  return new Intl.NumberFormat("en-US").format(tokens);
};
