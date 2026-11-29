import { act, useEffect, useRef } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ReactFlowProvider, useStoreApi, type Edge, type Node } from 'reactflow';
import { CanvasContextMenu } from './CanvasContextMenu';
import { useCanvasContextMenu } from './useCanvasContextMenu';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  document.body.innerHTML = '';
});

const graph = (): { nodes: Node[]; edges: Edge[] } => ({
  nodes: [
    { id: '1', position: { x: 0, y: 0 }, data: { label: 'One' }, selected: true },
    { id: '2', position: { x: 0, y: 0 }, data: { label: 'Two' }, selected: true },
    { id: '3', position: { x: 0, y: 0 }, data: { label: 'Three' } },
  ],
  edges: [{ id: 'a', source: '1', target: '2' }],
});

type Handlers = ReturnType<typeof useCanvasContextMenu>;
type Store = ReturnType<typeof useStoreApi>;

/**
 * A canvas stand-in inside a ReactFlowProvider: a wrapper with a graph area
 * and one focusable step, the menu, and a dialog outside the canvas.
 */
function Harness({ expose }: { expose: (handlers: Handlers, store: Store) => void }) {
  const wrapper = useRef<HTMLDivElement>(null);
  const store = useStoreApi();
  const menu = useCanvasContextMenu(wrapper);
  useEffect(() => expose(menu, store));
  return (
    <>
      <div ref={wrapper}>
        <div className="react-flow__renderer">
          <div className="react-flow__node" data-id="3" role="button" tabIndex={0}>Step 3</div>
          <div className="react-flow__node" data-id="1" role="button" tabIndex={0}>Step 1</div>
        </div>
        <CanvasContextMenu {...menu.menuProps} />
      </div>
      <div role="dialog" aria-label="Other dialog"><button type="button">OK</button></div>
    </>
  );
}

async function setup() {
  const onNodesChange = vi.fn();
  const onEdgesChange = vi.fn();
  let handlers: Handlers | null = null;
  let store: Store | null = null;
  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root!.render(
    <ReactFlowProvider>
      <Harness expose={(value, api) => { handlers = value; store = api; }} />
    </ReactFlowProvider>,
  ));
  const { nodes, edges } = graph();
  await act(async () => {
    store!.getState().setNodes(nodes);
    store!.getState().setEdges(edges);
    store!.setState({ onNodesChange, onEdgesChange, nodesSelectionActive: true });
  });
  const removed = () => [
    ...onNodesChange.mock.calls.flatMap(([changes]) => changes.map((change: { id: string }) => `node ${change.id}`)),
    ...onEdgesChange.mock.calls.flatMap(([changes]) => changes.map((change: { id: string }) => `edge ${change.id}`)),
  ].sort();
  return { handlers: () => handlers!, store: () => store!, removed };
}

const rightClick = (x = 40, y = 50) => {
  const preventDefault = vi.fn();
  const event = { preventDefault, clientX: x, clientY: y, currentTarget: document.body } as unknown as React.MouseEvent;
  return { event, preventDefault };
};
const menuItem = () => document.querySelector<HTMLElement>('[role="menuitem"]');
const openMenu = () => document.querySelector('[role="menu"]');
const press = (element: Element, key: string, init: KeyboardEventInit = {}) => act(async () => {
  element.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }));
});
/** Radix moves the focus on close in a timeout. */
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
const step = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)!;

describe('canvas context menu', () => {
  it('stays closed until a step is right-clicked', async () => {
    await setup();
    expect(openMenu()).toBeNull();
  });

  it('deletes the selection from a selected step, resets the selection frame and focuses a remaining step', async () => {
    const { handlers, store, removed } = await setup();
    const { event, preventDefault } = rightClick();
    await act(async () => handlers().onNodeContextMenu(event, graph().nodes[0]));
    expect(preventDefault).toHaveBeenCalled();
    expect(menuItem()?.textContent).toContain('Delete 2 steps');
    await act(async () => menuItem()!.click());
    expect(removed()).toEqual(['edge a', 'node 1', 'node 2']);
    expect(store().getState().nodesSelectionActive).toBe(false);
    expect(openMenu()).toBeNull();
    await settle();
    expect(document.activeElement).toBe(step('3'));
  });

  it('deletes one connection from a right-clicked connection', async () => {
    const { handlers, removed } = await setup();
    await act(async () => handlers().onEdgeContextMenu(rightClick().event, graph().edges[0]));
    expect(menuItem()?.textContent).toContain('Delete connection');
    await act(async () => menuItem()!.click());
    expect(removed()).toEqual(['edge a']);
  });

  it('closes when the right-clicked step changes or goes away', async () => {
    const { handlers, store, removed } = await setup();
    await act(async () => handlers().onNodeContextMenu(rightClick().event, graph().nodes[2]));
    expect(openMenu()).not.toBeNull();
    // A new object with the same content (a redraw) keeps the menu open.
    await act(async () => store().getState().setNodes(graph().nodes));
    expect(openMenu()).not.toBeNull();
    // An agent edit renames the step: the menu closes.
    await act(async () => store().getState().setNodes(graph().nodes.map((node) => (
      node.id === '3' ? { ...node, data: { label: 'Renamed' } } : node
    ))));
    expect(openMenu()).toBeNull();

    await act(async () => handlers().onEdgeContextMenu(rightClick().event, graph().edges[0]));
    expect(openMenu()).not.toBeNull();
    await act(async () => store().getState().setEdges([]));
    expect(openMenu()).toBeNull();
    expect(removed()).toEqual([]);
  });

  it('opens from Shift+F10 on a focused step and closes with Escape without deleting', async () => {
    const { removed } = await setup();
    step('3').focus();
    await press(step('3'), 'F10', { shiftKey: true });
    expect(menuItem()?.textContent).toContain('Delete step');
    expect(openMenu()?.classList.contains('nokey')).toBe(true);
    await press(document.activeElement!, 'Escape');
    expect(openMenu()).toBeNull();
    expect(removed()).toEqual([]);
    await settle();
    expect(document.activeElement).toBe(step('3'));
  });

  it('does not open from other keys', async () => {
    await setup();
    await press(step('3'), 'F10');
    expect(openMenu()).toBeNull();
  });
});

describe('canvas delete keys', () => {
  it('delete the selection from a focused step, and reset the selection frame', async () => {
    const { store, removed } = await setup();
    step('1').focus();
    await press(step('1'), 'Delete');
    expect(removed()).toEqual(['edge a', 'node 1', 'node 2']);
    expect(store().getState().nodesSelectionActive).toBe(false);
  });

  it('delete the selection with nothing focused, as after a selection frame', async () => {
    const { removed } = await setup();
    await press(document.body, 'Backspace');
    expect(removed()).toEqual(['edge a', 'node 1', 'node 2']);
  });

  it('do nothing while a dialog button outside the canvas has the focus', async () => {
    const { removed } = await setup();
    const ok = document.querySelector<HTMLElement>('[role="dialog"] button')!;
    ok.focus();
    await press(ok, 'Delete');
    await press(ok, 'Backspace');
    expect(removed()).toEqual([]);
  });

  it('do nothing inside the open menu', async () => {
    const { handlers, removed } = await setup();
    await act(async () => handlers().onNodeContextMenu(rightClick().event, graph().nodes[2]));
    await press(menuItem()!, 'Delete');
    expect(removed()).toEqual([]);
  });
});
