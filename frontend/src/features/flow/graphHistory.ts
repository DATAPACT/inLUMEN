/**
 * Snapshots and signatures for the canvas undo and redo history.
 * Pure functions: no React state, no storage and no network calls.
 * The undo and redo stacks themselves are kept in FlowCanvas.
 */
import type { Edge, Node } from 'reactflow';

/**
 * Sorted list of node ids with rounded positions. It changes only when a node is
 * added, removed or moved, so it can trigger a viewport fit without data edits.
 */
export const graphLayoutSignature = (graphNodes: Node[]) => graphNodes
  .map((node) => `${node.id}:${Math.round(node.position.x)}:${Math.round(node.position.y)}`)
  .sort()
  .join("|");

/** Maximum number of snapshots kept on each of the undo and redo stacks. */
export const GRAPH_HISTORY_LIMIT = 25;
/** Edits with the same coalesce key within this time (milliseconds) share one undo step. */
export const GRAPH_HISTORY_COALESCE_MS = 1200;

type GraphViewport = { x: number; y: number; zoom: number };

/**
 * One undo or redo entry. `signature` comes from graphHistorySignature and is used to
 * skip entries equal to the previous one; `timestamp` is in milliseconds since the epoch.
 */
export type GraphHistorySnapshot = {
  nodes: Node[];
  edges: Edge[];
  viewport: GraphViewport;
  updated_at: string | null;
  signature: string;
  coalesceKey?: string;
  timestamp: number;
};

const cloneGraphValue = <T,>(value: T): T => {
  if (typeof globalThis.structuredClone === "function") {
    return globalThis.structuredClone(value);
  }
  return JSON.parse(JSON.stringify(value)) as T;
};

/** Read a viewport from any value; missing or non-numeric fields become x 0, y 0, zoom 1. */
export const normalizeViewport = (viewport: unknown): GraphViewport => {
  const candidate = viewport && typeof viewport === "object"
    ? viewport as Partial<GraphViewport>
    : {};
  return {
    x: Number.isFinite(Number(candidate.x)) ? Number(candidate.x) : 0,
    y: Number.isFinite(Number(candidate.y)) ? Number(candidate.y) : 0,
    zoom: Number.isFinite(Number(candidate.zoom)) ? Number(candidate.zoom) : 1,
  };
};

const normalizeForHistorySignature = (value: unknown): unknown => {
  if (typeof File !== "undefined" && value instanceof File) {
    return {
      name: value.name,
      size: value.size,
      type: value.type,
      lastModified: value.lastModified,
    };
  }
  if (Array.isArray(value)) {
    return value.map(normalizeForHistorySignature);
  }
  if (value && typeof value === "object") {
    return Object.keys(value as Record<string, unknown>)
      .sort()
      .reduce<Record<string, unknown>>((acc, key) => {
        acc[key] = normalizeForHistorySignature((value as Record<string, unknown>)[key]);
        return acc;
      }, {});
  }
  return value ?? null;
};

/** Deep copy of the nodes with selection and drag state cleared, so these do not count as edits. */
export const cleanHistoryNodes = (nodes: Node[]): Node[] =>
  cloneGraphValue(nodes).map((node) => ({
    ...node,
    selected: false,
    dragging: false,
  }));

/** Deep copy of the edges with selection state cleared. */
export const cleanHistoryEdges = (edges: Edge[]): Edge[] =>
  cloneGraphValue(edges).map((edge) => ({
    ...edge,
    selected: false,
  }));

/**
 * Stable JSON string of the graph content (ids, types, positions, data, edge ends).
 * Object keys are sorted and File objects are reduced to name, size, type and date,
 * so two graphs with equal content give equal strings. Selection state is ignored.
 */
export const graphHistorySignature = (nodes: Node[], edges: Edge[]) => JSON.stringify({
  nodes: nodes.map((node) => ({
    id: String(node.id),
    type: node.type ?? null,
    position: {
      x: Number.isFinite(Number(node.position?.x)) ? Number(node.position?.x) : 0,
      y: Number.isFinite(Number(node.position?.y)) ? Number(node.position?.y) : 0,
    },
    data: normalizeForHistorySignature(node.data || {}),
  })),
  edges: edges.map((edge) => ({
    id: edge.id ?? "",
    source: String(edge.source || ""),
    target: String(edge.target || ""),
    sourceHandle: edge.sourceHandle ?? null,
    targetHandle: edge.targetHandle ?? null,
    type: edge.type ?? null,
    data: normalizeForHistorySignature(edge.data || {}),
  })),
});

/**
 * Short 32-bit FNV-1a hash of a signature, as "fnv1a-xxxxxxxx". Sent with undo and
 * redo requests to the backend to identify snapshots; not a security hash.
 */
export const graphHistoryFingerprint = (signature: string) => {
  let hash = 2166136261;
  for (let index = 0; index < signature.length; index += 1) {
    hash ^= signature.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return `fnv1a-${(hash >>> 0).toString(16).padStart(8, "0")}`;
};

/** Build an undo entry from the current graph: cleaned copies, signature and the time now. */
export const buildGraphHistorySnapshot = (
  nodes: Node[],
  edges: Edge[],
  viewport: unknown,
  updatedAt: string | null,
): GraphHistorySnapshot => {
  const cleanNodes = cleanHistoryNodes(nodes);
  const cleanEdges = cleanHistoryEdges(edges);
  return {
    nodes: cleanNodes,
    edges: cleanEdges,
    viewport: normalizeViewport(viewport),
    updated_at: updatedAt,
    signature: graphHistorySignature(cleanNodes, cleanEdges),
    timestamp: Date.now(),
  };
};
