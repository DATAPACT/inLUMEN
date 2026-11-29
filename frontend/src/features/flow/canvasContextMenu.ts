// Logic of the right-click menu of the canvas that does not need React:
// which steps and connections a "Delete" removes, the label of the menu item,
// and which keys open the menu.

import type { Edge, Node } from 'reactflow';

/** The keys that delete the selected steps and connections on the canvas. */
export const CANVAS_DELETE_KEYS = ['Backspace', 'Delete'];

/** What was right-clicked: one step, one connection, or the selection frame. */
export type CanvasMenuSubject =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  | { kind: 'selection' };

export type CanvasMenuTargets = { nodes: Node[]; edges: Edge[] };

/**
 * The steps and connections that "Delete" removes.
 * A step that is part of a selection of several steps stands for the whole
 * selection, as the Delete key does. A step outside the selection stands for
 * itself only. A connection stands for itself only. Connections of a removed
 * step are removed with it by ReactFlow.
 */
export function canvasMenuTargets(subject: CanvasMenuSubject, nodes: Node[], edges: Edge[]): CanvasMenuTargets {
  const selectedNodes = nodes.filter((node) => node.selected);
  const selectedEdges = edges.filter((edge) => edge.selected);
  if (subject.kind === 'selection') return { nodes: selectedNodes, edges: selectedEdges };
  if (subject.kind === 'edge') {
    const edge = edges.find((candidate) => candidate.id === subject.id);
    return { nodes: [], edges: edge ? [edge] : [] };
  }
  const node = nodes.find((candidate) => candidate.id === subject.id);
  if (!node) return { nodes: [], edges: [] };
  if (node.selected && selectedNodes.length > 1) return { nodes: selectedNodes, edges: selectedEdges };
  return { nodes: [node], edges: [] };
}

/** Text of the delete item, for example "Delete step" or "Delete 3 steps". */
export function canvasMenuDeleteLabel(targets: CanvasMenuTargets): string {
  const steps = targets.nodes.length;
  if (steps === 0) return targets.edges.length > 1 ? `Delete ${targets.edges.length} connections` : 'Delete connection';
  return steps === 1 ? 'Delete step' : `Delete ${steps} steps`;
}

/** True for the context-menu key and for Shift+F10, which open the menu of the focused step. */
export function isContextMenuKey(event: Pick<KeyboardEvent, 'key' | 'shiftKey'>): boolean {
  return event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10');
}

/**
 * True when a key press deletes the selected steps and connections: Delete or
 * Backspace with the focus on a step or connection of this canvas, or with
 * nothing focused (after a selection frame was drawn). Never in a text field,
 * and never with the focus on a control outside the graph, such as a dialog
 * button, a select or the canvas toolbar. ReactFlow's own handler listened on
 * the whole document and deleted behind open dialogs.
 */
export function isCanvasDeleteKey(
  event: Pick<KeyboardEvent, 'key' | 'target' | 'altKey' | 'ctrlKey' | 'metaKey'>,
  canvas: Element | null,
): boolean {
  if (!CANVAS_DELETE_KEYS.includes(event.key) || event.altKey || event.ctrlKey || event.metaKey) return false;
  const target = event.target;
  if (!canvas || !(target instanceof Element)) return false;
  const page = target.ownerDocument;
  if (target === page.body || target === page.documentElement) return true;
  if (!canvas.contains(target) || !target.closest('.react-flow__renderer')) return false;
  const editable = ['INPUT', 'SELECT', 'TEXTAREA'].includes(target.nodeName)
    || (target instanceof HTMLElement && target.isContentEditable)
    || target.closest('.nokey') !== null;
  return !editable;
}

/**
 * What the user sees of a step: its kind and its name. Other fields are
 * rebuilt on every change (validation issues, connected ports) or filled in
 * by a sync with the server, and would close the menu without a reason.
 */
function stepSignature(node: Node): string {
  const data = (node.data ?? {}) as Record<string, unknown>;
  return JSON.stringify([node.type, data.type ?? null, data.label ?? null]);
}

/**
 * True while every step and connection that a menu was opened for is still
 * on the canvas as the user saw it: a step with the same kind and name, a
 * connection with the same ends. An agent edit, a version switch or an undo
 * can remove or replace them.
 */
export function canvasMenuTargetsPresent(targets: CanvasMenuTargets, nodes: Node[], edges: Edge[]): boolean {
  const nodesById = new Map(nodes.map((node) => [node.id, node]));
  const edgesById = new Map(edges.map((edge) => [edge.id, edge]));
  return targets.nodes.every((saved) => {
    const node = nodesById.get(saved.id);
    return node !== undefined && (node.data === saved.data || stepSignature(node) === stepSignature(saved));
  })
    && targets.edges.every((saved) => {
      const edge = edgesById.get(saved.id);
      return edge !== undefined
        && edge.source === saved.source && edge.target === saved.target
        && (edge.sourceHandle ?? null) === (saved.sourceHandle ?? null)
        && (edge.targetHandle ?? null) === (saved.targetHandle ?? null);
    });
}
