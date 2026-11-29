/**
 * Labels, messages and request options for the code generation dialog in FlowCanvas.
 * Pure functions: they do not call the API and do not render; the job data
 * comes from the caller.
 */
import type { PipelineGenerationJob, PipelineScriptGenerationMode } from '@/features/flow/flowPersistence';

/**
 * Request options for a generation mode. "draft" runs static checks only with no repair;
 * "validated" executes the pipeline on sample data (included only when hasInputFiles
 * is true) and allows up to 4 repair attempts. Neither allows a deterministic fallback.
 */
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

/** Message for a failed run: the job error, else the first run error, else the persistence reason, else a generic text. */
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

/** The failed or invalid step of a run, only when exactly one step failed; otherwise undefined. */
export const failedGenerationStep = (job: PipelineGenerationJob | null) => {
  const steps = job?.generation_run?.steps || [];
  const failed = steps.filter((step) =>
    ["invalid", "failed"].includes(String(step.status || "").toLowerCase()),
  );
  return failed.length === 1 ? failed[0] : undefined;
};

/**
 * Lower-case label for a backend stage key. A missing stage reads as "waiting";
 * an unknown key is shown in lower case with underscores replaced by spaces.
 */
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

/**
 * Label for a run or step status. Known statuses get a capitalised label and a
 * missing status reads as "In progress"; an unknown status is shown in lower case
 * with underscores replaced by spaces.
 */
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

/**
 * Cost in US dollars as a currency string, or "Not reported" when the value is
 * missing or not finite. Positive costs below 0.01 USD get 4 to 6 decimals (up
 * to 8 below 0.0001) so they do not round to $0.00.
 */
export const formatGenerationCost = (cost: number | null | undefined) => {
  if (typeof cost !== "number" || !Number.isFinite(cost)) return "Not reported";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: cost > 0 && cost < 0.01 ? 4 : 2,
    maximumFractionDigits: cost > 0 && cost < 0.0001 ? 8 : cost > 0 && cost < 0.01 ? 6 : 2,
  }).format(cost);
};

/** Token count with thousands separators, or "Not reported" when the backend sent none. */
export const formatGenerationTokens = (tokens: number | null | undefined) => {
  if (typeof tokens !== "number" || !Number.isFinite(tokens)) return "Not reported";
  return new Intl.NumberFormat("en-US").format(tokens);
};
