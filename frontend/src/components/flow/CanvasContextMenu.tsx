/**
 * The right-click menu of the editable canvas: "Delete" on a step, on a
 * selection of steps, or on a connection. It deletes through ReactFlow's
 * `deleteElements`, the same path as the Delete and Backspace keys, so undo,
 * autosave and the backend clean-up behave as for a key press.
 * Read-only canvases (previews, the reusable pipeline viewer) do not use it.
 */
import { useRef } from 'react';
import { Trash2 } from 'lucide-react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import type { CanvasMenuSubject, CanvasMenuTargets } from '@/features/flow/canvasContextMenu';

export type OpenMenu = {
  subject: CanvasMenuSubject;
  /** What Delete removed when the menu opened; the menu closes when they change. */
  targets: CanvasMenuTargets;
  /** Place of the menu, relative to the canvas wrapper. */
  x: number;
  y: number;
  label: string;
  /** Element that had the focus before the menu opened. */
  returnFocus: HTMLElement | null;
};

type CanvasContextMenuProps = {
  menu: OpenMenu | null;
  onDelete: () => void;
  onClose: () => void;
  /** Moves the focus when the menu has closed. */
  onCloseFocus: (returnFocus: HTMLElement | null) => void;
};

export function CanvasContextMenu({ menu, onDelete, onClose, onCloseFocus }: CanvasContextMenuProps) {
  // The last open menu stays in place while the menu closes (fade-out, and
  // the focus return that runs after `menu` is already null).
  const lastMenu = useRef<OpenMenu | null>(null);
  if (menu) lastMenu.current = menu;
  const shown = menu ?? lastMenu.current;
  return (
    <DropdownMenu open={menu !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DropdownMenuTrigger asChild>
        {/* Anchor of the menu at the pointer; not in the tab order. */}
        <button
          type="button"
          tabIndex={-1}
          aria-label="Canvas actions"
          className="pointer-events-none absolute h-0 w-0 overflow-hidden opacity-0"
          style={{ left: shown?.x ?? 0, top: shown?.y ?? 0 }}
        />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        // `nokey`: Delete and Backspace in the menu do not delete the selection.
        className="nokey min-w-40"
        align="start"
        side="bottom"
        sideOffset={2}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onCloseFocus(lastMenu.current?.returnFocus ?? null);
        }}
      >
        {shown && (
          <DropdownMenuItem className="gap-2 focus:bg-muted focus:text-foreground" onSelect={onDelete}>
            <Trash2 className="h-3.5 w-3.5 text-destructive" aria-hidden="true" />
            {shown.label}
            <DropdownMenuShortcut className="pl-4 text-muted-foreground opacity-100">Del</DropdownMenuShortcut>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
