/**
 * API client for the saved pipeline: graph nodes and edges, versions, workspace clear,
 * provenance exports and code generation runs. Each function makes one backend request
 * through apiFetch, which adds auth and, for graph writes, the If-Match revision.
 * Does not touch React state or the canvas, and does not show toasts; callers handle errors.
 */
import { rememberGraphRead, persistenceEpoch } from "./persistenceState";
import { Connection, Edge, Node } from 'reactflow';
import { apiFetch } from '@/lib/apiFetch';
import { INLUMEN_API_URL } from '@/config/api';
import {
  buildCodegenLLMRequestConfig,
  ChatbotConfig,
} from '@/features/chat/chatbotService';
import {
  normalizeType,
  pickBackendUpdatableProps,
} from '@/features/nodes/nodeSchema';

/** Version uid of the Main pipeline. */
export const MAIN_PIPELINE_VERSION_UID = 'main';

/** Graph as stored for a pipeline version; extra backend fields are kept as they are. */
export type PipelineVersionGraph = {
  updated_at?: string | null;
  nodes?: Node[];
  edges?: Edge[];
  viewport?: unknown;
  [key: string]: unknown;
};

/** Version metadata returned by the versions endpoints. Timestamps are ISO strings. */
export type PipelineVersionSummary = {
  uid: string;
  name: string;
  version?: string;
  description?: string | null;
  version_index?: number;
  is_main?: boolean;
  node_count?: number;
  edge_count?: number;
  file_count?: number;
  created_at?: string | null;
  updated_at?: string | null;
  pipeline_updated_at?: string | null;
};

/** Result of restoring a version: its metadata, its graph and the restored file references. */
export type PipelineVersionRestore = {
  version: PipelineVersionSummary;
  graph: PipelineVersionGraph;
  file_restore?: Array<Record<string, unknown>>;
};

/** Result of copying a version to Main; `source_version` is the version that was copied. */
export type PipelineVersionSetMainResult = PipelineVersionRestore & {
  source_version?: PipelineVersionSummary;
};

/** Result of clearing the workspace: counts of deleted items and the new, empty Main graph. */
export type PipelineWorkspaceClearResult = {
  status?: string;
  message?: string;
  deleted_step_flow_ids?: string[];
  deleted_version_uids?: string[];
  deleted_version_count?: number;
  deleted_entity_count?: number;
  deleted_provenance_event_count?: number;
  provenance_cleared?: boolean;
  version: PipelineVersionSummary;
  graph: PipelineVersionGraph;
  chat_reset?: boolean;
  storage_cleanup?: Array<Record<string, unknown>>;
  run_cleanup?: Record<string, unknown>;
};

/** Pipeline-level version label, description and active version uid. */
export type PipelineOverviewMetadata = {
  version?: string;
  description?: string;
  active_version_uid?: string;
  created_at?: string | null;
  updated_at?: string | null;
};

/** Code generation mode, sent as `generation_mode`; the default is "validated". */
export type PipelineScriptGenerationMode = "draft" | "validated";
/** Which steps get new code: only missing or changed ones, the selected ones, or all. */
export type PipelineScriptGenerationScope = "missing_changed" | "selected" | "all";

/** Code status of one step before generation: whether its code is current and who owns it. */
export type PipelineGenerationPreflightNode = {
  flow_id: string;
  label: string;
  type?: string;
  runtime_status: "missing" | "current" | "stale" | "invalid" | "manual" | "modified";
  ownership: "none" | "generated" | "user";
  reusable: boolean;
  code_files?: string[];
  validation_status?: string;
};

/** Backend plan for a generation run: target, reused and protected steps, and available sample data. */
export type PipelineGenerationPreflight = {
  scope: PipelineScriptGenerationScope;
  nodes: PipelineGenerationPreflightNode[];
  node_count: number;
  target_flow_ids: string[];
  target_count: number;
  selected_flow_ids: string[];
  reusable_flow_ids: string[];
  reused_count: number;
  replacement_flow_ids: string[];
  replacement_count: number;
  protected_flow_ids: string[];
  protected_count: number;
  requires_full_generation?: boolean;
  candidate_flow_ids?: string[];
  candidate_count?: number;
  sample_data: {
    has_sample_data?: boolean;
    sample_file_count?: number;
    sample_nodes?: Array<{
      flow_id?: string;
      label?: string;
      type?: string;
      files?: Array<{ filename?: string; kind?: string; format?: string }>;
    }>;
  };
};

/** Options for a code generation request. Missing values get the defaults in buildPipelineGenerationPayload. */
export type PipelineScriptGenerationOptions = {
  mode?: PipelineScriptGenerationMode;
  scope?: PipelineScriptGenerationScope;
  selectedFlowIds?: string[];
  overwriteManualCode?: boolean;
  includeSampleData?: boolean;
  validationMode?: "static" | "unit" | "edge" | "pipeline_sample";
  generationStrategy?: "auto" | "single_pass" | "per_node";
  allowDeterministicFallback?: boolean;
  repairAttempts?: number;
  /** Pipeline request from the design chat; always sent to the code model. */
  pipelineRequest?: string;
  /** Optional extra notes typed in the Generate dialog. */
  userInstruction?: string;
};

/** Progress and validation result of one step in a generation run. */
export type PipelineGenerationRunStep = {
  flow_id?: string;
  status?: string;
  stage?: string;
  attempts?: number;
  validation_report?: {
    status?: string;
    errors?: string[];
    warnings?: string[];
  } | null;
};

/** Progress of a generation run: per-step results, stage timings (ms) and token usage. */
export type PipelineGenerationRun = {
  run_id?: string;
  status?: string;
  mode?: string;
  steps?: PipelineGenerationRunStep[];
  errors?: string[];
  warnings?: string[];
  stage_timings_ms?: Record<string, number>;
  current_stage?: string;
  stage_started_at?: string | null;
  progress_updated_at?: string | null;
  progress_revision?: number;
  generation_usage?: {
    request_count?: number;
    usage_reported_count?: number;
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    total_tokens?: number | null;
    cost_usd?: number | null;
  } | null;
};

/** Background generation job as returned by /api/pipeline/generation-runs. Durations are in ms. */
export type PipelineGenerationJob = {
  run_id?: string;
  status?: string;
  resumed_from_run_id?: string | null;
  resume_from_flow_id?: string | null;
  generation_run?: PipelineGenerationRun | null;
  result?: unknown;
  error?: string | null;
  mode?: string;
  generation_scope?: PipelineScriptGenerationScope;
  target_flow_ids?: string[];
  reusable_flow_ids?: string[];
  preflight?: PipelineGenerationPreflight;
  model?: { provider?: string; model?: string };
  data_awareness?: {
    has_sample_data?: boolean;
    sample_file_count?: number;
    sample_nodes?: Array<Record<string, unknown>>;
  };
  persistence?: {
    status?: string;
    reason?: string;
    result?: unknown;
    warning?: string;
  };
  created_at?: string | null;
  updated_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  queue_duration_ms?: number | null;
  timing_interrupted?: boolean;
};

/** Prompt text that describes the pipeline for use with an external coding tool. */
export type ExternalRuntimePrompt = {
  prompt: string;
  filename?: string;
  node_count?: number;
  input_policy?: "user_supplied" | string;
};

/** Creates a node on the server with its editable properties and position. Logs and rethrows on error. */
export const addNodeToBackend = async (node: Node) => {
  try {
    const nodeType = normalizeType(node.data?.type);
    const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/nodes`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        properties: {
          ...pickBackendUpdatableProps(node.id, node.data ?? {}, nodeType),
          x: node.position?.x ?? 0,
          y: node.position?.y ?? 0,
        },
      }),
    });

    if (!response.ok) throw new Error('Failed to add node');
    const result = await response.json();
    console.log("[flowPersistence.ts] Graph add_node:", result);
  } catch (err) {
    console.error("[flowPersistence.ts] Graph add node error:", err);
    throw err;
  }
};

/** Saves the canvas position of one node. Logs a warning and rethrows on error. */
export const updateNodePositionInBackend = async (node: Node) => {
  try {
    const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/nodes/position`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        flow_id: node.id,
        x: node.position.x,
        y: node.position.y,
      }),
    });
    if (!response.ok) throw new Error("Failed to save node position");
  } catch (e) {
    console.warn("[flowPersistence.ts] Failed to update node position:", e);
    throw e;
  }
};

/** Creates an edge between two nodes, including the source and target ports when given. Rethrows on error. */
export const addEdgeToBackend = async (
  sourceNode: Node,
  targetNode: Node,
  connection?: Pick<Edge, "sourceHandle" | "targetHandle"> | Connection,
) => {
  try {
    const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/edges`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        properties: {
          flow_id_source: sourceNode.id,
          flow_id_target: targetNode.id,
          source_port: connection?.sourceHandle ?? null,
          target_port: connection?.targetHandle ?? null,
        },
      }),
    });

    if (!response.ok) throw new Error('Failed to add edge');
    const result = await response.json();
    console.log("[flowPersistence.ts] Graph adding edge:", result);
  } catch (err) {
    console.error("[flowPersistence.ts] Graph adding edge error:", err);
    throw err;
  }
};

/** Deletes the edge between two nodes (matched by ports). Throws if the server deleted nothing. */
export const deleteEdgeFromBackend = async (
  sourceNode: Node,
  targetNode: Node,
  connection?: Pick<Edge, "sourceHandle" | "targetHandle">,
) => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/edges`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      properties: {
        flow_id_source: sourceNode.id,
        flow_id_target: targetNode.id,
        source_port: connection?.sourceHandle ?? null,
        target_port: connection?.targetHandle ?? null,
      },
    }),
  });

  if (!response.ok) {
    const message = await response.text().catch(() => "");
    throw new Error(message || 'Failed to delete edge');
  }
  const result = await response.json();
  if (Number(result?.deleted_count) < 1) {
    throw new Error("The backend did not find the selected connection.");
  }
  console.log("[flowPersistence.ts] Graph deleting edge:", result);
  return result;
};

/** Deletes one node by flow id. Logs and rethrows on error. */
export const deleteNodeFromBackend = async (nodeId: string) => {
  try {
    const response = await apiFetch(
      `${INLUMEN_API_URL}/api/graph/nodes/${encodeURIComponent(nodeId)}`,
      { method: 'DELETE' },
    );
    if (!response.ok) throw new Error('Failed to delete node');
    const result = await response.json();
    console.log("[flowPersistence.ts] Graph delete_node:", result);
  } catch (err) {
    console.error("[flowPersistence.ts] deleteNodeFromBackend error:", err);
    throw err;
  }
};

/** Deletes all nodes of the current graph on the server. Logs and rethrows on error. */
export const clearBackendGraph = async () => {
  try {
    const response = await apiFetch(`${INLUMEN_API_URL}/api/graph/nodes`, {
      method: 'DELETE',
    });
    if (!response.ok) throw new Error('Failed to clear graph');
    const result = await response.json();
    console.log("Backend graph cleared:", result);
  } catch (err) {
    console.error("[flowPersistence.ts] clearBackendGraph error:", err);
    throw err;
  }
};

/** Last update time of the saved pipeline as an ISO string, or null. */
export const fetchPipelineUpdatedAt = async (): Promise<string | null> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/updated-at`, { method: "GET" });
  if (!res.ok) throw new Error("Failed to fetch pipeline updated_at");
  const data = await res.json();
  return data?.updated_at ?? null;
};

/** Reads the saved graph and records its revision (see rememberGraphRead) for later writes. */
export const fetchPipelineGraph = async () => {
  const epoch = persistenceEpoch();
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/graph`, { method: "GET" });
  if (!res.ok) throw new Error("Failed to fetch pipeline graph");
  const graph = await res.json();
  if (graph && typeof graph === "object") rememberGraphRead(graph, res, epoch);
  return graph;
};

/** Lists the saved versions; returns [] when the response has no list. */
export const fetchPipelineVersions = async (): Promise<PipelineVersionSummary[]> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions`, { method: "GET" });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to fetch pipeline versions (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  return Array.isArray(data?.versions) ? data.versions : [];
};

/** Saves the given graph as a new named version. Throws if the response has no version uid. */
export const savePipelineVersion = async (
  name: string,
  graph: PipelineVersionGraph,
): Promise<PipelineVersionSummary> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, graph }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to save pipeline version (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid) {
    throw new Error("Saved version response did not include a version id.");
  }
  return data.version;
};

/** Saves the given graph as the Main version. Throws if the response has no version uid. */
export const savePipelineMain = async (
  graph: PipelineVersionGraph,
): Promise<PipelineVersionSummary> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions/main`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ graph }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to save main pipeline version (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid) {
    throw new Error("Main version response did not include a version id.");
  }
  return data.version;
};

/** The server refused an autosave because the named version is no longer the active one (409). */
export class InactiveVersionError extends Error {
  constructor(message: string, readonly activeVersionUid: string | null) { super(message); }
}

/** Reads the stored graph of one version without changing anything; null when the version does not exist. */
export const fetchPipelineVersionGraph = async (versionUid: string): Promise<PipelineVersionGraph | null> => {
  const res = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/versions/graph?uid=${encodeURIComponent(versionUid)}`,
    { method: "GET" },
  );
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`Failed to read pipeline version (${res.status})`);
  const data = await res.json().catch(() => ({}));
  return data?.graph && Array.isArray(data.graph.nodes) ? data.graph : { nodes: [], edges: [] };
};

/** Reads the pipeline overview: version name, description and active version uid. */
export const fetchPipelineOverviewMetadata = async (): Promise<PipelineOverviewMetadata> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/overview`, { method: "GET" });
  if (!res.ok) throw new Error(`Failed to fetch overview (${res.status})`);
  return res.json().catch(() => ({}));
};

/**
 * Saves the given graph into the version with this uid and name. Throws
 * InactiveVersionError when the server says that version is not active (409),
 * and an Error when the response has no version uid.
 */
export const savePipelineActiveVersion = async (
  graph: PipelineVersionGraph,
  versionUid: string,
  versionName: string,
): Promise<PipelineVersionSummary> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions/active`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ graph, uid: versionUid, name: versionName }),
  });
  if (res.status === 409) {
    const problem = await res.json().catch(() => ({}));
    if (problem?.code === "inactive_version") {
      throw new InactiveVersionError(
        typeof problem.error === "string" ? problem.error : "The version is no longer active.",
        typeof problem.active_version_uid === "string" ? problem.active_version_uid : null,
      );
    }
  }
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to save active pipeline version (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid) {
    throw new Error("Active version response did not include a version id.");
  }
  return data.version;
};

/** Saves the pipeline version label, description and active version uid. */
export const updatePipelineOverviewMetadata = async (
  metadata: {
    version: string;
    description: string;
    activeVersionUid?: string;
  },
): Promise<PipelineOverviewMetadata> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/overview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      version: metadata.version,
      description: metadata.description,
      active_version_uid: metadata.activeVersionUid,
    }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to update pipeline overview (${res.status}): ${txt}`);
  }
  return res.json().catch(() => ({}));
};

/** Loads a saved version as the current graph on the server and returns its graph. */
export const restorePipelineVersion = async (
  versionUid: string,
): Promise<PipelineVersionRestore> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ uid: versionUid }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to restore pipeline version (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid || !data?.graph) {
    throw new Error("Restore response did not include a version graph.");
  }
  return data as PipelineVersionRestore;
};

/** Copies a saved version into Main on the server and returns the new Main graph. */
export const setPipelineVersionAsMain = async (
  versionUid: string,
): Promise<PipelineVersionSetMainResult> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions/set-main`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ uid: versionUid }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to set pipeline version as Main (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid || !data?.graph) {
    throw new Error("Set Main response did not include a version graph.");
  }
  return data as PipelineVersionSetMainResult;
};

/** Deletes a saved version. */
export const deletePipelineVersion = async (
  versionUid: string,
): Promise<{ deleted_uid?: string; remaining_count?: number; pipeline_updated_at?: string | null }> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/versions`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ uid: versionUid }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to delete pipeline version (${res.status}): ${txt}`);
  }
  return res.json().catch(() => ({}));
};

/**
 * Clears the whole workspace on the server (graph, versions, files, runs, provenance)
 * and resets the given chat session. Cannot be undone. Returns the empty Main graph.
 */
export const clearPipelineWorkspace = async (
  chatSessionId?: string | null,
): Promise<PipelineWorkspaceClearResult> => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/workspace/clear-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: chatSessionId || null }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to clear workspace (${res.status}): ${txt}`);
  }
  const data = await res.json().catch(() => ({}));
  if (!data?.version?.uid || !data?.graph) {
    throw new Error("Clear all response did not include the Main graph.");
  }
  return data as PipelineWorkspaceClearResult;
};

/** Downloads the provenance PDF report, for one version when a uid is given. */
export const fetchProvenanceReport = async (
  versionUid?: string | null,
): Promise<Blob> => {
  const params = new URLSearchParams();
  if (versionUid) params.set("version_uid", versionUid);
  const query = params.toString();
  const res = await apiFetch(`${INLUMEN_API_URL}/api/provenance/report${query ? `?${query}` : ""}`, {
    method: "GET",
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to generate provenance report (${res.status}): ${txt}`);
  }
  return res.blob();
};

/** Downloads the provenance as PROV-O JSON-LD, for one version when a uid is given. */
export const fetchProvenanceProvO = async (
  versionUid?: string | null,
): Promise<Blob> => {
  const params = new URLSearchParams();
  if (versionUid) params.set("version_uid", versionUid);
  const query = params.toString();
  const res = await apiFetch(`${INLUMEN_API_URL}/api/provenance/prov-o${query ? `?${query}` : ""}`, {
    method: "GET",
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to generate PROV-O provenance (${res.status}): ${txt}`);
  }
  return res.blob();
};

/** Restores an undo or redo snapshot on the server and records one provenance event for it. */
export const restoreBackendGraphHistory = async (
  graph: PipelineVersionGraph,
  direction: "undo" | "redo",
  details: Record<string, unknown>,
) => {
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/history/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ graph, direction, details }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`Failed to restore graph history (${res.status}): ${txt}`);
  }
  return res.json().catch(() => ({}));
};

/** Replaces the saved graph with the given nodes, edges and optional settings. */
export const rebuildBackendFromFlow = async (
  nodes: Node[],
  edges: Edge[],
  settings?: Record<string, unknown>,
) => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/graph`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ graph: { nodes, edges, ...(settings ? { settings } : {}) } }),
  });
  if (!response.ok) throw new Error(`Graph save failed (${response.status}). The saved graph was preserved.`);
  return response.json();
};

/**
 * Saves an accepted AI graph proposal, but only if the server graph still has
 * `expectedGraphRevision`. On a 409 conflict it throws a message asking for a new proposal.
 */
export const applyPipelineGraphPreview = async (
  graph: PipelineVersionGraph,
  versionUid: string,
  versionName: string,
  expectedGraphRevision: string,
) => {
  if (!expectedGraphRevision) {
    throw new Error("The graph revision could not be verified. Reload the canvas before applying this proposal.");
  }
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/graph`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      graph,
      active_version_uid: versionUid,
      version_name: versionName,
    }),
  }, { expectedGraphRevision });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    if (response.status === 409 || payload?.code === "graph_conflict") {
      throw new Error("This proposal is out of date because the saved graph changed. Your current pipeline was kept; ask the assistant for a fresh proposal.");
    }
    throw new Error(`Could not apply the graph proposal (${response.status}).`);
  }
  return response.json().catch(() => ({}));
};

const buildPipelineGenerationPayload = (
  activeChatbotConfig?: ChatbotConfig,
  options: PipelineScriptGenerationOptions = {},
) => {
  if (!activeChatbotConfig) {
    throw new Error("Select an LLM configuration before generating code.");
  }
  return {
    llm_config: buildCodegenLLMRequestConfig(activeChatbotConfig),
    include_sample_data: options.includeSampleData ?? true,
    validation_mode: options.validationMode ?? "pipeline_sample",
    generation_strategy: options.generationStrategy ?? "auto",
    generation_mode: options.mode ?? "validated",
    generation_scope: options.scope ?? "missing_changed",
    selected_flow_ids: options.selectedFlowIds ?? [],
    overwrite_manual_code: options.overwriteManualCode ?? false,
    allow_deterministic_fallback: options.allowDeterministicFallback ?? false,
    repair_attempts: options.repairAttempts ?? 7,
    high_level_prompt: options.pipelineRequest?.trim() || "",
    additional_instructions: options.userInstruction?.trim() || "",
  };
};

/** Asks the server which steps a generation run would change, without generating code. */
export const preparePipelineScriptGeneration = async (
  options: Pick<
    PipelineScriptGenerationOptions,
    "scope" | "selectedFlowIds"
  > = {},
): Promise<PipelineGenerationPreflight> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-preflight`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        generation_scope: options.scope ?? "missing_changed",
        selected_flow_ids: options.selectedFlowIds ?? [],
      }),
    },
  );
  if (!response.ok) {
    const payload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    throw new Error(
      formatPipelineGenerationError(payload, response.status, response.statusText),
    );
  }
  return response.json();
};

/** Builds a prompt that describes the pipeline for an external coding tool. */
export const prepareExternalRuntimePrompt = async (
  highLevelPrompt = "",
): Promise<ExternalRuntimePrompt> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/external-runtime-prompt`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        high_level_prompt: highLevelPrompt.trim(),
      }),
    },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    throw new Error(
      formatPipelineGenerationError(
        errorPayload,
        response.status,
        response.statusText,
      ),
    );
  }
  return response.json();
};

/**
 * Generates step code in one blocking request. Throws if no LLM configuration is given;
 * on a server error the thrown Error carries the response body in `payload`.
 */
export const generatePipelineScripts = async (
  activeChatbotConfig?: ChatbotConfig,
  options: PipelineScriptGenerationOptions = {},
) => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/generate-scripts`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(buildPipelineGenerationPayload(activeChatbotConfig, options)),
  });
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    const message = formatPipelineGenerationError(
      errorPayload,
      response.status,
      response.statusText,
    );
    const error = new Error(message);
    (error as Error & { payload?: unknown }).payload = errorPayload;
    throw error;
  }
  return response.json();
};

/**
 * Starts code generation as a background job and returns it; poll it with
 * fetchPipelineScriptGenerationRun. Errors carry the response body in `payload`.
 */
export const startPipelineScriptGenerationRun = async (
  activeChatbotConfig?: ChatbotConfig,
  options: PipelineScriptGenerationOptions = {},
): Promise<PipelineGenerationJob> => {
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/generation-runs`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(buildPipelineGenerationPayload(activeChatbotConfig, options)),
  });
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    const message = formatPipelineGenerationError(
      errorPayload,
      response.status,
      response.statusText,
    );
    const error = new Error(message);
    (error as Error & { payload?: unknown }).payload = errorPayload;
    throw error;
  }
  return response.json();
};

/** Lists the most recent generation jobs, at most `limit`. */
export const listPipelineScriptGenerationRuns = async (
  limit = 20,
): Promise<PipelineGenerationJob[]> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-runs?limit=${encodeURIComponent(limit)}`,
    { method: "GET" },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    throw new Error(
      formatPipelineGenerationError(
        errorPayload,
        response.status,
        response.statusText,
      ),
    );
  }
  const payload = await response.json().catch(() => ({ runs: [] }));
  return Array.isArray(payload?.runs) ? payload.runs : [];
};

/** Deletes the generation run history on the server. */
export const clearPipelineScriptGenerationRuns = async (): Promise<void> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-runs`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    throw new Error(
      formatPipelineGenerationError(
        errorPayload,
        response.status,
        response.statusText,
      ),
    );
  }
};

/** Reads the current state of one generation job. Errors carry the response body in `payload`. */
export const fetchPipelineScriptGenerationRun = async (
  runId: string,
): Promise<PipelineGenerationJob> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-runs/${encodeURIComponent(runId)}`,
    { method: "GET" },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    const message = formatPipelineGenerationError(
      errorPayload,
      response.status,
      response.statusText,
    );
    const error = new Error(message);
    (error as Error & { payload?: unknown }).payload = errorPayload;
    throw error;
  }
  return response.json();
};

/** Cancels a generation job and returns its final state. Errors carry the response body in `payload`. */
export const cancelPipelineScriptGenerationRun = async (
  runId: string,
): Promise<PipelineGenerationJob> => {
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-runs/${encodeURIComponent(runId)}`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    const message = formatPipelineGenerationError(
      errorPayload,
      response.status,
      response.statusText,
    );
    const error = new Error(message);
    (error as Error & { payload?: unknown }).payload = errorPayload;
    throw error;
  }
  return response.json();
};

/**
 * Resumes a generation job to repair code, from `flowId` when given, using the
 * code generation model. Throws if no LLM configuration is given.
 */
export const resumePipelineScriptGenerationRun = async (
  runId: string,
  activeChatbotConfig?: ChatbotConfig,
  options: {
    flowId?: string;
    repairAttempts?: number;
    userInstruction?: string;
  } = {},
): Promise<PipelineGenerationJob> => {
  if (!activeChatbotConfig) {
    throw new Error("Select an LLM configuration before repairing generated code.");
  }
  const response = await apiFetch(
    `${INLUMEN_API_URL}/api/pipeline/generation-runs/${encodeURIComponent(runId)}/resume`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        llm_config: buildCodegenLLMRequestConfig(activeChatbotConfig),
        flow_id: options.flowId || "",
        repair_attempts: options.repairAttempts ?? 7,
        user_instruction: options.userInstruction || "",
      }),
    },
  );
  if (!response.ok) {
    const errorPayload = await response.json().catch(async () => ({
      error: await response.text().catch(() => ""),
    }));
    const message = formatPipelineGenerationError(
      errorPayload,
      response.status,
      response.statusText,
    );
    const error = new Error(message);
    (error as Error & { payload?: unknown }).payload = errorPayload;
    throw error;
  }
  return response.json();
};

const formatPipelineGenerationError = (
  payload: unknown,
  status: number,
  statusText: string,
) => {
  if (!payload || typeof payload !== "object") {
    return `Failed to generate pipeline scripts: ${status} ${statusText}`;
  }
  const body = payload as {
    error?: unknown;
    details?: {
      invalid_nodes?: Array<{
        flow_id?: unknown;
        validation_report?: {
          errors?: unknown;
          warnings?: unknown;
        };
      }>;
      integration_validation?: {
        errors?: unknown;
        warnings?: unknown;
      };
      generation_run?: {
        run_id?: unknown;
        steps?: Array<{
          flow_id?: unknown;
          stage?: unknown;
          status?: unknown;
          validation_report?: {
            errors?: unknown;
          } | null;
        }>;
      };
    };
  };
  const lines: string[] = [
    typeof body.error === "string"
      ? body.error
      : `Failed to generate pipeline scripts: ${status} ${statusText}`,
  ];
  const invalidNodes = Array.isArray(body.details?.invalid_nodes)
    ? body.details.invalid_nodes
    : [];
  invalidNodes.slice(0, 4).forEach((node) => {
    const errors = Array.isArray(node.validation_report?.errors)
      ? node.validation_report.errors
      : [];
    const firstError = errors.find((item) => typeof item === "string");
    if (firstError) {
      lines.push(`Node ${String(node.flow_id || "?")}: ${firstError}`);
    }
  });
  const integrationErrors = Array.isArray(body.details?.integration_validation?.errors)
    ? body.details?.integration_validation?.errors
    : [];
  const firstIntegrationError = integrationErrors.find((item) => typeof item === "string");
  if (firstIntegrationError && lines.length < 5) {
    lines.push(String(firstIntegrationError));
  }
  const runId = body.details?.generation_run?.run_id;
  if (typeof runId === "string" && runId.trim()) {
    lines.push(`Generation run: ${runId.trim()}`);
  }
  const failedStep = Array.isArray(body.details?.generation_run?.steps)
    ? body.details.generation_run.steps.find((step) => step.status !== "valid")
    : undefined;
  if (failedStep && lines.length < 7) {
    const stepErrors = Array.isArray(failedStep.validation_report?.errors)
      ? failedStep.validation_report?.errors
      : [];
    const firstStepError = stepErrors.find((item) => typeof item === "string");
    const stage = typeof failedStep.stage === "string" ? failedStep.stage : "unknown";
    lines.push(
      `Run step ${String(failedStep.flow_id || "?")} (${stage}): ${
        firstStepError || String(failedStep.status || "invalid")
      }`,
    );
  }
  return lines.join("\n");
};

/** Uploads a pipeline source file. Does not throw on a server error; it only logs a warning. */
export const uploadPipelineSourceFile = async (file: File): Promise<void> => {
  const form = new FormData();
  form.append("file", file);
  const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/source`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    console.warn(
      `[flowPersistence.ts] Pipeline source upload not available (${res.status}): ${txt}`,
    );
    return;
  }
  console.log("[flowPersistence.ts] Pipeline source saved to MinIO:", file.name);
};
