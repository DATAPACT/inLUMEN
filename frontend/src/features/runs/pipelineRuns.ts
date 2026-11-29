/**
 * API client for background pipeline runs: start, follow, cancel, list, and
 * read or download run outputs. Every call goes through apiFetch and throws an
 * Error with the server message when the response is not OK.
 * Holds no state and does not render; the run panel owns polling.
 */
import { INLUMEN_API_URL } from '@/config/api';
import { apiFetch } from '@/lib/apiFetch';


/** Run lifecycle states as reported by the backend. */
export type PipelineRunStatus =
  | 'queued'
  | 'preparing'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled';

/** One run as returned by the backend (schema `inlumen.pipeline-run@1`). Timestamps are ISO strings. */
export type PipelineRunRecord = {
  schema_version: 'inlumen.pipeline-run@1';
  run_id: string;
  status: PipelineRunStatus;
  engine: string;
  execution_mode: string;
  snapshot: {
    snapshot_id: string;
    graph_sha256: string;
    pipeline_id?: string | null;
    pipeline_version?: string | null;
    active_version_uid?: string | null;
    node_count: number;
    edge_count: number;
  };
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  cancel_requested_at?: string | null;
  event_cursor: number;
  progress?: {
    phase?: string | null;
    message?: string | null;
    active_node_id?: string | null;
    active_node_name?: string | null;
    node_elapsed_seconds?: number | null;
    heartbeat_at?: string | null;
    resource_profile?: string | null;
    resource_cpu?: number | null;
    resource_memory_bytes?: number | null;
    resource_reason?: string | null;
    queue_position?: number | null;
    admitted_at?: string | null;
    observed_at?: string | null;
  } | null;
  error?: { code?: string; message?: string; details?: unknown } | null;
  result?: {
    status?: string;
    outputs?: Array<Record<string, unknown>>;
    steps?: Array<Record<string, unknown>>;
  } | null;
};

/** One entry of a run's event log; `id` is the cursor for fetchPipelineRunEvents. */
export type PipelineRunEvent = {
  id: number;
  timestamp: string;
  type: string;
  status?: PipelineRunStatus | null;
  message?: string | null;
  node_id?: string | null;
  flow_id?: string | null;
};

/** What the backend runner supports and how many run slots are free. */
export type RunnerCapabilities = {
  background_runs: boolean;
  execution_available: boolean;
  adapter: string;
  execution_mode: string;
  max_outstanding_runs: number;
  outstanding_run_count: number;
  available_run_slots: number;
  summary_persistence: boolean;
  message?: string | null;
};

/** Current load on the execution worker (outstanding, active and queued runs). */
export type ExecutionWorkload = {
  outstanding_runs: number;
  max_outstanding_runs: number;
  worker_available: boolean;
  active_runs?: number;
  queued_runs?: number;
  max_active_runs?: number;
  observed_at?: string;
};

/** GET the current execution workload. */
export const fetchExecutionWorkload = async (): Promise<ExecutionWorkload> => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline-runs/workload`);
  return responseJson<ExecutionWorkload>(response, 'Workload information is unavailable.');
};

const responseJson = async <T>(response: Response, fallback: string): Promise<T> => {
  const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
  if (!response.ok) {
    throw new Error(String(payload.error || payload.detail || fallback));
  }
  return payload as T;
};

/** GET the runner capabilities. */
export const fetchRunnerCapabilities = async (): Promise<RunnerCapabilities> => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline-runs/capabilities`);
  return responseJson<RunnerCapabilities>(response, 'Failed to load pipeline runner capabilities.');
};

/** GET the most recent runs, at most `limit`. Returns [] when the payload has no run list. */
export const listPipelineRuns = async (limit = 20): Promise<PipelineRunRecord[]> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline-runs?limit=${encodeURIComponent(limit)}`,
  );
  const payload = await responseJson<{ runs?: PipelineRunRecord[] }>(
    response,
    'Failed to load pipeline runs.',
  );
  return Array.isArray(payload.runs) ? payload.runs : [];
};

/** Options sent with a new run request. */
export type PipelineRunOptions = {
  /** reuse: take earlier results of unchanged steps; refresh: run every step again. */
  cache?: 'reuse' | 'refresh';
  /** Run this step and every step after it again. */
  rerun_from?: string;
};

/** Window event dispatched by startPipelineRun; `detail` is the new PipelineRunRecord. */
export const PIPELINE_RUN_STARTED_EVENT = 'inlumen:pipeline-run-started';

/**
 * POST a new run. The idempotency key lets the backend treat a repeated request
 * as the same run. On success, dispatches PIPELINE_RUN_STARTED_EVENT on window.
 */
export const startPipelineRun = async (
  idempotencyKey: string,
  options: PipelineRunOptions = {},
): Promise<PipelineRunRecord> => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline-runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ idempotency_key: idempotencyKey, ...options }),
  });
  const run = await responseJson<PipelineRunRecord>(response, 'Failed to start the pipeline run.');
  // Runs can start outside the run panel (for example from a node); let it follow them.
  window.dispatchEvent(new CustomEvent(PIPELINE_RUN_STARTED_EVENT, { detail: run }));
  return run;
};

/** GET the current state of one run. */
export const getPipelineRun = async (runId: string): Promise<PipelineRunRecord> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}`,
  );
  return responseJson<PipelineRunRecord>(response, 'Failed to refresh the pipeline run.');
};

/** Ask the backend to cancel a run (DELETE). The returned record may still be `cancelling`. */
export const cancelPipelineRun = async (runId: string): Promise<PipelineRunRecord> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}`,
    { method: 'DELETE' },
  );
  return responseJson<PipelineRunRecord>(response, 'Failed to cancel the pipeline run.');
};

/** GET the run events with an id greater than `after`; continue from `next_cursor`. */
export const fetchPipelineRunEvents = async (
  runId: string,
  after = 0,
): Promise<{ events: PipelineRunEvent[]; next_cursor: number }> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}/events?after=${encodeURIComponent(after)}`,
  );
  return responseJson<{ events: PipelineRunEvent[]; next_cursor: number }>(
    response,
    'Failed to load pipeline run events.',
  );
};

const downloadRunFile = async (url: string, fallbackName: string): Promise<void> => {
  const response = await apiFetch(url);
  if (!response.ok) {
    await responseJson(response, 'Failed to download run artifact.');
  }
  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  const disposition = response.headers.get('Content-Disposition') || '';
  const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || fallbackName;
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(objectUrl);
};

/** Download the run lineage as PROV-O JSON-LD. Triggers a browser download. */
export const downloadPipelineRunLineage = (runId: string): Promise<void> =>
  downloadRunFile(
    `${INLUMEN_API_URL}/api/provenance/prov-o?run_id=${encodeURIComponent(runId)}`,
    `inlumen-run-lineage-${runId}.jsonld`,
  );

/** Download the run bundle as a zip file. Triggers a browser download. */
export const downloadPipelineRunBundle = (runId: string): Promise<void> =>
  downloadRunFile(
    `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}/bundle`,
    `inlumen-dagster-run-${runId}.zip`,
  );

const encodeOutputPath = (path: string) => path.split('/').map(encodeURIComponent).join('/');

const runOutputUrl = (runId: string, path: string) =>
  `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}/outputs/${encodeOutputPath(path)}`;

/**
 * Download one run output. `path` is relative to the run output folder;
 * `filename` is used only when the server sends no Content-Disposition name.
 */
export const downloadPipelineRunOutput = (
  runId: string,
  path: string,
  filename: string,
): Promise<void> => downloadRunFile(runOutputUrl(runId, path), filename);

/** One column of a table preview. */
export type RunOutputPreviewColumn = { name: string; type: string };

type RunOutputPreviewBase = {
  path: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  source_node?: string | null;
  port?: string | null;
  offset?: number;
  next_offset?: number | null;
  has_more?: boolean;
};

/**
 * A preview of one run output, shaped by `kind`. Tables, JSON and text are paged:
 * `next_offset` is a byte offset to pass back, and `has_more` says whether it exists.
 */
export type RunOutputPreview = RunOutputPreviewBase & (
  | { kind: 'table'; columns: RunOutputPreviewColumn[]; rows: string[][] }
  | { kind: 'json'; value: unknown }
  | { kind: 'text' | 'markdown'; text: string }
  | { kind: 'image' | 'audio' | 'video' | 'pdf'; inline: boolean }
  | { kind: 'binary' }
);

/**
 * GET a preview page of one run output. `offset` is the byte offset from the
 * previous page's `next_offset`; zero or missing values are not sent.
 */
export const fetchPipelineRunOutputPreview = async (
  runId: string,
  path: string,
  options: { offset?: number; limit?: number } = {},
): Promise<RunOutputPreview> => {
  const params = new URLSearchParams();
  if (options.offset) params.set('offset', String(options.offset));
  if (options.limit) params.set('limit', String(options.limit));
  const query = params.toString();
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline-runs/${encodeURIComponent(runId)}/preview/${encodeOutputPath(path)}${query ? `?${query}` : ''}`,
  );
  return responseJson<RunOutputPreview>(response, 'Failed to preview the run output.');
};

/** Fetch an output's bytes for in-page display (images, PDFs, media). */
export const fetchPipelineRunOutputBlob = async (runId: string, path: string): Promise<Blob> => {
  const response = await apiFetch(`${runOutputUrl(runId, path)}?disposition=inline`);
  if (!response.ok) {
    await responseJson(response, 'Failed to load the run output.');
  }
  return response.blob();
};

/** True while a run can still change state (queued, preparing, running or cancelling). */
export const isActivePipelineRun = (status: PipelineRunStatus): boolean =>
  ['queued', 'preparing', 'running', 'cancelling'].includes(status);
