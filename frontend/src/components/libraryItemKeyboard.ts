import type React from "react";

/**
 * Props that make a library item usable without a mouse: it is reachable with
 * Tab, announced as a button, and Enter or Space adds it to the canvas.
 */
export function libraryItemKeyboardProps(label: string, add: (() => void) | undefined) {
  if (!add) return {};
  return {
    role: "button" as const,
    tabIndex: 0,
    "aria-label": `Add ${label} to the canvas`,
    onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => {
      if (event.target !== event.currentTarget) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        add();
      }
    },
  };
}
