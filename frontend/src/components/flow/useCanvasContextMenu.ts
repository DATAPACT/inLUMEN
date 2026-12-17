// State and handlers of the right-click menu of the canvas (CanvasContextMenu),
// and the Delete and Backspace keys of the canvas.
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useReactFlow, useStoreApi, type Edge, type Node } from 'reactflow';
import type { OpenMenu } from '@/components/flow/CanvasContextMenu';
import {
  canvasMenuDeleteLabel,
  canvasMenuTargets,
  canvasMenuTargetsPresent,
  isCanvasDeleteKey,
  isContextMenuKey,
  type CanvasMenuSubject,
  type CanvasMenuTargets,
} from '@/features/flow/canvasContextMenu';

/**
 * State and handlers of the canvas menu, for a component inside a
 * ReactFlowProvider. Pass the handlers to ReactFlow (with `deleteKeyCode={null}`)
 * and render `CanvasContextMenu` with `menuProps` inside the wrapper element.
 * The context-menu key and Shift+F10 open the menu of the focused step;
 * Delete and Backspace delete the selection (see `isCanvasDeleteKey`).
 */
export function useCanvasContextMenu(wrapperRef: React.RefObject<HTMLElement | null>) {
  const store = useStoreApi();
  const { deleteElements } = useReactFlow();
  const [menu, setMenu] = useState<OpenMenu | null>(null);
  const deletedIdsRef = useRef<string[] | null>(null);

  const graph = useCallback(() => {
    const { getNodes, edges } = store.getState();
    return { nodes: getNodes(), edges };
  }, [store]);

  /**
   * Deletes through ReactFlow's `deleteElements`, as its own key handler did,
   * so undo, autosave and the backend clean-up run as for any deletion.
   */
  const remove = useCallback((targets: CanvasMenuTargets) => {
    if (targets.nodes.length === 0 && targets.edges.length === 0) return;
    deletedIdsRef.current = targets.nodes.map((node) => node.id);
    deleteElements(targets);
    store.setState({ nodesSelectionActive: false });
  }, [deleteElements, store]);

  /** After a deletion the focus goes to a remaining step, or to the canvas. */
  const focusAfterDelete = useCallback(() => {
    const wrapper = wrapperRef.current;
    const deleted = deletedIdsRef.current ?? [];
    deletedIdsRef.current = null;
    if (!wrapper) return;
    const remaining = Array.from(wrapper.querySelectorAll<HTMLElement>('.react-flow__node[data-id]'))
      .find((element) => !deleted.includes(element.getAttribute('data-id') ?? ''));
    if (remaining) {
      remaining.focus();
      return;
    }
    if (!wrapper.hasAttribute('tabindex')) wrapper.setAttribute('tabindex', '-1');
    wrapper.focus();
  }, [wrapperRef]);

  const open = useCallback((subject: CanvasMenuSubject, clientX: number, clientY: number, anchor: Element | null) => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const { nodes, edges } = graph();
    const targets = canvasMenuTargets(subject, nodes, edges);
    if (targets.nodes.length === 0 && targets.edges.length === 0) return;
    // A menu opened from the keyboard has no pointer position: use the element.
    let x = clientX;
    let y = clientY;
    if (x === 0 && y === 0 && anchor) {
      const rect = anchor.getBoundingClientRect();
      x = rect.left + 12;
      y = rect.bottom;
    }
    const bounds = wrapper.getBoundingClientRect();
    setMenu({
      subject,
      targets,
      x: x - bounds.left,
      y: y - bounds.top,
      label: canvasMenuDeleteLabel(targets),
      returnFocus: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    });
  }, [graph, wrapperRef]);

  const onNodeContextMenu = useCallback((event: React.MouseEvent, node: Node) => {
    event.preventDefault();
    open({ kind: 'node', id: node.id }, event.clientX, event.clientY, event.currentTarget as Element);
  }, [open]);

  const onEdgeContextMenu = useCallback((event: React.MouseEvent, edge: Edge) => {
    event.preventDefault();
    open({ kind: 'edge', id: edge.id }, event.clientX, event.clientY, event.currentTarget as Element);
  }, [open]);

  const onSelectionContextMenu = useCallback((event: React.MouseEvent) => {
    event.preventDefault();
    open({ kind: 'selection' }, event.clientX, event.clientY, event.currentTarget as Element);
  }, [open]);

  // The context-menu key and Shift+F10 on a focused step.
  useEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!isContextMenuKey(event) || !(event.target instanceof Element)) return;
      const nodeElement = event.target.closest('.react-flow__node');
      const id = nodeElement?.getAttribute('data-id');
      if (!nodeElement || !id) return;
      event.preventDefault();
      open({ kind: 'node', id }, 0, 0, nodeElement);
    };
    wrapper.addEventListener('keydown', onKeyDown);
    return () => wrapper.removeEventListener('keydown', onKeyDown);
  }, [open, wrapperRef]);

  // Delete and Backspace: on the document, to also work with nothing focused
  // after a selection frame; `isCanvasDeleteKey` keeps them out of dialogs.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat || !isCanvasDeleteKey(event, wrapperRef.current)) return;
      const { nodes, edges } = graph();
      const targets = canvasMenuTargets({ kind: 'selection' }, nodes, edges);
      if (targets.nodes.length === 0 && targets.edges.length === 0) return;
      const focusWasOnCanvas = event.target instanceof Element && wrapperRef.current?.contains(event.target);
      remove(targets);
      if (focusWasOnCanvas) window.requestAnimationFrame(focusAfterDelete);
      else deletedIdsRef.current = null;
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [focusAfterDelete, graph, remove, wrapperRef]);

  // Close the menu when its steps or connections change under it (an agent
  // edit, a version switch, an undo). Subscribed only while the menu is open.
  useEffect(() => {
    if (!menu) return undefined;
    const check = () => {
      const { nodes, edges } = graph();
      if (!canvasMenuTargetsPresent(menu.targets, nodes, edges)) setMenu(null);
    };
    check();
    return store.subscribe(check);
  }, [graph, menu, store]);

  const close = useCallback(() => setMenu(null), []);

  const deleteTargets = useCallback(() => {
    if (!menu) return;
    const { nodes, edges } = graph();
    remove(canvasMenuTargets(menu.subject, nodes, edges));
  }, [graph, menu, remove]);

  /** Focus when the menu closes: after a deletion as above, else back where it was. */
  const onCloseFocus = useCallback((returnFocus: HTMLElement | null) => {
    if (deletedIdsRef.current !== null) focusAfterDelete();
    else if (returnFocus?.isConnected) returnFocus.focus();
  }, [focusAfterDelete]);

  return {
    onNodeContextMenu,
    onEdgeContextMenu,
    onSelectionContextMenu,
    menuProps: { menu, onDelete: deleteTargets, onClose: close, onCloseFocus },
  };
}
