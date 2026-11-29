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
