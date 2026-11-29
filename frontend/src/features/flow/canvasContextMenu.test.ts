import { describe, expect, it } from 'vitest';
import type { Edge, Node } from 'reactflow';
import {
  CANVAS_DELETE_KEYS,
  canvasMenuDeleteLabel,
  canvasMenuTargets,
  isContextMenuKey,
} from './canvasContextMenu';

const node = (id: string, selected = false): Node => ({ id, position: { x: 0, y: 0 }, data: {}, selected });
const edge = (id: string, source: string, target: string, selected = false): Edge => ({ id, source, target, selected });
const ids = (items: { id: string }[]) => items.map((item) => item.id);

describe('canvas menu targets', () => {
  const nodes = [node('1', true), node('2', true), node('3')];
  const edges = [edge('a', '1', '2', true), edge('b', '2', '3')];

  it('deletes the whole selection from a selected step of several', () => {
    const targets = canvasMenuTargets({ kind: 'node', id: '1' }, nodes, edges);
    expect(ids(targets.nodes)).toEqual(['1', '2']);
    expect(ids(targets.edges)).toEqual(['a']);
    expect(canvasMenuDeleteLabel(targets)).toBe('Delete 2 steps');
  });

  it('deletes only the step from a step outside the selection', () => {
    const targets = canvasMenuTargets({ kind: 'node', id: '3' }, nodes, edges);
    expect(ids(targets.nodes)).toEqual(['3']);
    expect(targets.edges).toEqual([]);
    expect(canvasMenuDeleteLabel(targets)).toBe('Delete step');
  });

  it('deletes only the step when it is the one selected step', () => {
    const targets = canvasMenuTargets({ kind: 'node', id: '1' }, [node('1', true), node('2')], []);
    expect(ids(targets.nodes)).toEqual(['1']);
  });

  it('deletes only the connection from a connection', () => {
    const targets = canvasMenuTargets({ kind: 'edge', id: 'b' }, nodes, edges);
    expect(targets.nodes).toEqual([]);
    expect(ids(targets.edges)).toEqual(['b']);
    expect(canvasMenuDeleteLabel(targets)).toBe('Delete connection');
  });

  it('deletes the selection from the selection frame', () => {
    const targets = canvasMenuTargets({ kind: 'selection' }, nodes, edges);
    expect(ids(targets.nodes)).toEqual(['1', '2']);
    expect(ids(targets.edges)).toEqual(['a']);
  });

  it('finds nothing for a step or connection that is gone', () => {
    expect(canvasMenuTargets({ kind: 'node', id: '9' }, nodes, edges)).toEqual({ nodes: [], edges: [] });
    expect(canvasMenuTargets({ kind: 'edge', id: 'z' }, nodes, edges)).toEqual({ nodes: [], edges: [] });
  });
});

describe('canvas menu keys', () => {
  it('opens on the context-menu key and on Shift+F10 only', () => {
    expect(isContextMenuKey({ key: 'ContextMenu', shiftKey: false })).toBe(true);
    expect(isContextMenuKey({ key: 'F10', shiftKey: true })).toBe(true);
    expect(isContextMenuKey({ key: 'F10', shiftKey: false })).toBe(false);
    expect(isContextMenuKey({ key: 'Delete', shiftKey: true })).toBe(false);
  });

  it('deletes with both Delete and Backspace', () => {
    expect(CANVAS_DELETE_KEYS).toEqual(['Backspace', 'Delete']);
  });
});
