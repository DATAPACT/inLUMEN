/**
 * Types of the backend deployment responses, and helpers that turn them into
 * text and download groups for the Sidebar.
 * Does not call the API and does not create blob URLs; the Sidebar does both.
 */
import type { DeploymentBundleFile } from '@/features/deployment/deploymentBundleZip';

/** Response body of `/agentic_generate_dockerfiles`: Dockerfiles and runtime files per flow. */
export type DockerfileGenerationResponse = {
  dockerfiles?: Array<{
    dockerfile_filename?: string;
    content?: string;
    flow_id?: string;
  }>;
  runtime_artifacts?: Array<{
    flow_id?: string;
    data_contract?: {
      inputs?: Array<Record<string, unknown>>;
    };
    files?: Array<{
      filename?: string;
      content?: string;
      content_type?: string;
    }>;
  }>;
  deployment_files?: DeploymentBundleFile[];
  input_files?: DeploymentBundleFile[];
  root_flow_ids?: string[];
};

/** Backend validation of a generated bundle, overall and per target (Argo, Dagster). */
export type DeploymentValidationReport = {
  ok?: boolean;
  errors?: string[];
  argo?: { ok?: boolean; errors?: string[] } | null;
  dagster?: {
    ok?: boolean;
    errors?: string[];
    steps?: Array<{ ok?: boolean; output?: string }>;
  } | null;
};

/** What the backend changed, if anything, to repair a bundle that failed validation. */
export type DeploymentRepairReport = {
  ok?: boolean;
  changed?: boolean;
  actions?: string[];
};

/** Response body of `/agentic_generate_deployment_bundle`. */
export type DeploymentBundleGenerationResponse = {
  files?: DeploymentBundleFile[];
  manifest?: Record<string, unknown>;
  validation_report?: DeploymentValidationReport | null;
  repair_report?: DeploymentRepairReport | null;
  run?: PipelineRunResult | null;
};

/** Result of a pipeline run returned with a bundle. Output sizes are in bytes. */
export type PipelineRunResult = {
  run_id?: string;
  status?: string;
  engine?: string;
  created_at?: string;
  package_manager?: string;
  outputs?: Array<{ path?: string; filename?: string; size_bytes?: number }>;
};

/**
 * One error text from a failed bundle response, made of up to four messages
 * joined by spaces: the validation errors (overall, Dagster, Argo), then the last
 * line of the last failed Dagster step's output that contains
 * `FileNotFoundError:`, `ValueError:` or `RuntimeError:` (other Python errors are
 * not picked up). `payload.error` is used only when none of these exist, and
 * `fallback` when the result is still empty. Duplicate messages are removed.
 */
export const deploymentFailureMessage = (
  payload: Record<string, unknown>,
  fallback: string,
) => {
  const report = payload.validation_report as DeploymentValidationReport | undefined;
  const messages = [
    ...(Array.isArray(report?.errors) ? report.errors : []),
    ...(Array.isArray(report?.dagster?.errors) ? report.dagster.errors : []),
    ...(Array.isArray(report?.argo?.errors) ? report.argo.errors : []),
  ];
  const failedStep = [...(report?.dagster?.steps || [])]
    .reverse()
    .find((step) => step.ok === false);
  const diagnostic = String(failedStep?.output || "")
    .split("\n")
    .map((line) => line.trim())
    .reverse()
    .find((line) => /(?:FileNotFoundError|ValueError|RuntimeError):/.test(line));
  if (diagnostic) messages.push(diagnostic);
  if (messages.length === 0 && typeof payload.error === "string") {
    messages.push(payload.error);
  }
  return Array.from(new Set(messages.filter(Boolean))).slice(0, 4).join(" ") || fallback;
};

/** A runtime file offered for download; `url` is a blob URL owned by the Sidebar. */
export type RuntimeArtifactDownload = { name: string; url: string };
/** The workflow YAML offered for download with the Argo bundle; `url` is a blob URL. */
export type YamlDownload = { name: string; url: string };
/** The zipped deployment bundle for one target; `url` is a blob URL. */
export type DeploymentBundleDownload = { name: string; url: string; target: "argo" | "dagster" };
/**
 * Groups downloads by node. Names of the form `nodes__<node-slug>__<file>` go to
 * a group labelled from the slug (without its `node-<n>-` prefix, in title case);
 * all other names go to "Other files". Groups keep the order of first appearance.
 */
export const groupRuntimeArtifactDownloads = (downloads: RuntimeArtifactDownload[]) => {
  const groups = new Map<string, {
    label: string;
    downloads: Array<RuntimeArtifactDownload & { displayName: string }>;
  }>();

  downloads.forEach((download) => {
    const [scope, nodeSlug, ...filenameParts] = download.name.split("__");
    const isNodeFile = scope === "nodes" && Boolean(nodeSlug) && filenameParts.length > 0;
    const key = isNodeFile ? `${scope}__${nodeSlug}` : "other";
    const label = isNodeFile
      ? nodeSlug
          .replace(/^node-\d+-/, "")
          .split("-")
          .filter(Boolean)
          .map((word) => `${word.charAt(0).toUpperCase()}${word.slice(1)}`)
          .join(" ")
      : "Other files";
    const group = groups.get(key) || { label, downloads: [] };
    group.downloads.push({
      ...download,
      displayName: isNodeFile ? filenameParts.join("__") : download.name,
    });
    groups.set(key, group);
  });

  return Array.from(groups.entries()).map(([key, group]) => ({ key, ...group }));
};
