import { act, useRef } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Edge, Node, ReactFlowInstance } from 'reactflow';
import { CanvasContextMenu } from './CanvasContextMenu';
import { useCanvasContextMenu } from './useCanvasContextMenu';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  document.body.innerHTML = '';
});

const nodes: Node[] = [
  { id: '1', position: { x: 0, y: 0 }, data: {}, selected: true },
  { id: '2', position: { x: 0, y: 0 }, data: {}, selected: true },
  { id: '3', position: { x: 0, y: 0 }, data: {} },
];
const edges: Edge[] = [{ id: 'a', source: '1', target: '2' }];

type Handlers = ReturnType<typeof useCanvasContextMenu>;

/** A canvas stand-in: a wrapper with one focusable step, and the menu. */
function Harness({ instance, expose }: { instance: ReactFlowInstance; expose: (handlers: Handlers) => void }) {
  const wrapper = useRef<HTMLDivElement>(null);
  const menu = useCanvasContextMenu(instance, wrapper);
  expose(menu);
  return (
    <div ref={wrapper}>
      <div className="react-flow__node" data-id="3" role="button" tabIndex={0}>Step 3</div>
      <CanvasContextMenu {...menu.menuProps} />
    </div>
  );
}

async function setup() {
  const deleteElements = vi.fn();
  const instance = { getNodes: () => nodes, getEdges: () => edges, deleteElements } as unknown as ReactFlowInstance;
  let handlers: Handlers | null = null;
  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root!.render(<Harness instance={instance} expose={(value) => { handlers = value; }} />));
  return { deleteElements, handlers: () => handlers!, };
}

const rightClick = (x = 40, y = 50) => {
  const preventDefault = vi.fn();
  const event = { preventDefault, clientX: x, clientY: y, currentTarget: document.body } as unknown as React.MouseEvent;
  return { event, preventDefault };
};
const menuItem = () => document.querySelector<HTMLElement>('[role="menuitem"]');

describe('canvas context menu', () => {
  it('stays closed until a step is right-clicked', async () => {
    await setup();
    expect(document.querySelector('[role="menu"]')).toBeNull();
  });

  it('deletes the selection from a selected step through deleteElements', async () => {
    const { deleteElements, handlers } = await setup();
    const { event, preventDefault } = rightClick();
    await act(async () => handlers().onNodeContextMenu(event, nodes[0]));
    expect(preventDefault).toHaveBeenCalled();
    expect(menuItem()?.textContent).toContain('Delete 2 steps');
    await act(async () => menuItem()!.click());
    expect(deleteElements).toHaveBeenCalledWith({ nodes: [nodes[0], nodes[1]], edges: [] });
    expect(document.querySelector('[role="menu"]')).toBeNull();
  });

  it('deletes one connection from a right-clicked connection', async () => {
    const { deleteElements, handlers } = await setup();
    await act(async () => handlers().onEdgeContextMenu(rightClick().event, edges[0]));
    expect(menuItem()?.textContent).toContain('Delete connection');
    await act(async () => menuItem()!.click());
    expect(deleteElements).toHaveBeenCalledWith({ nodes: [], edges: [edges[0]] });
  });

  it('opens from Shift+F10 on a focused step and closes with Escape without deleting', async () => {
    const { deleteElements } = await setup();
    const step = document.querySelector<HTMLElement>('.react-flow__node')!;
    step.focus();
    await act(async () => {
      step.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true }));
    });
    expect(menuItem()?.textContent).toContain('Delete step');
    expect(document.querySelector('[role="menu"]')?.classList.contains('nokey')).toBe(true);
    await act(async () => {
      document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    });
    expect(document.querySelector('[role="menu"]')).toBeNull();
    expect(deleteElements).not.toHaveBeenCalled();
  });

  it('does not open from other keys', async () => {
    await setup();
    const step = document.querySelector<HTMLElement>('.react-flow__node')!;
    await act(async () => {
      step.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', bubbles: true }));
    });
    expect(document.querySelector('[role="menu"]')).toBeNull();
  });
});
