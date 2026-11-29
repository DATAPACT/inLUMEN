// State and handlers of the right-click menu of the canvas (CanvasContextMenu).
import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { Edge, Node, ReactFlowInstance } from 'reactflow';
import type { OpenMenu } from '@/components/flow/CanvasContextMenu';
import {
  canvasMenuDeleteLabel,
  canvasMenuTargets,
  isContextMenuKey,
  type CanvasMenuSubject,
} from '@/features/flow/canvasContextMenu';

/**
 * State and handlers of the canvas menu. Pass the handlers to ReactFlow and
 * render `CanvasContextMenu` with `menuProps` inside the wrapper element.
 * The context-menu key and Shift+F10 open the menu of the focused step.
 */
export function useCanvasContextMenu(
  instance: ReactFlowInstance | null,
  wrapperRef: React.RefObject<HTMLElement>,
) {
  const [menu, setMenu] = useState<OpenMenu | null>(null);
  const instanceRef = useRef(instance);
  instanceRef.current = instance;

  const open = useCallback((subject: CanvasMenuSubject, clientX: number, clientY: number, anchor: Element | null) => {
    const current = instanceRef.current;
    const wrapper = wrapperRef.current;
    if (!current || !wrapper) return;
    const targets = canvasMenuTargets(subject, current.getNodes(), current.getEdges());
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
      x: x - bounds.left,
      y: y - bounds.top,
      label: canvasMenuDeleteLabel(targets),
      returnFocus: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    });
  }, [wrapperRef]);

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

  const close = useCallback(() => setMenu(null), []);

  const deleteTargets = useCallback(() => {
    const current = instanceRef.current;
    if (!current || !menu) return;
    const targets = canvasMenuTargets(menu.subject, current.getNodes(), current.getEdges());
    current.deleteElements(targets);
  }, [menu]);

  return {
    onNodeContextMenu,
    onEdgeContextMenu,
    onSelectionContextMenu,
    menuProps: { menu, onDelete: deleteTargets, onClose: close },
  };
}
