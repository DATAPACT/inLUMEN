import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/apiFetch", () => ({ apiFetch: vi.fn() }));

import { PaletteGroup } from "@/components/sidebar/PaletteGroup";
import { libraryItemKeyboardProps } from "@/components/libraryItemKeyboard";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const render = async (count: number, open = true, filter = "", matchCount = count) => {
  const container = document.createElement("div");
  const root = createRoot(container);
  const onOpenChange = vi.fn();
  await act(async () => root.render(
    <PaletteGroup title="Plugins" count={count} open={open} onOpenChange={onOpenChange}
      actionLabel="Manage" onAction={vi.fn()} filter={filter} onFilterChange={vi.fn()} matchCount={matchCount}>
      <span data-testid="row">row</span>
    </PaletteGroup>,
  ));
  return { container, root, onOpenChange };
};

describe("PaletteGroup", () => {
  it("shows the count and offers a filter only once the group grows long", async () => {
    const short = await render(5);
    expect(short.container.textContent).toContain("(5)");
    expect(short.container.querySelector('input[aria-label="Filter plugins"]')).toBeNull();
    await act(async () => short.root.unmount());

    const long = await render(6);
    expect(long.container.querySelector('input[aria-label="Filter plugins"]')).not.toBeNull();
    await act(async () => long.root.unmount());
  });

  it("collapses its rows and reports when a filter matches nothing", async () => {
    const closed = await render(8, false);
    expect(closed.container.querySelector('[data-testid="row"]')).toBeNull();
    const toggle = closed.container.querySelector("button[aria-expanded]") as HTMLButtonElement;
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    await act(async () => toggle.click());
    expect(closed.onOpenChange).toHaveBeenCalledWith(true);
    await act(async () => closed.root.unmount());

    const empty = await render(8, true, "zzz", 0);
    expect(empty.container.textContent).toContain("No plugins match “zzz”.");
    await act(async () => empty.root.unmount());
  });
});

describe("libraryItemKeyboardProps", () => {
  const renderItem = async (add?: () => void) => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => root.render(
      <div {...libraryItemKeyboardProps("Source", add)} draggable data-testid="item"><span>Source</span></div>,
    ));
    return { item: container.querySelector('[data-testid="item"]') as HTMLElement, root };
  };

  it("makes an item a focusable button that adds with Enter or Space", async () => {
    const add = vi.fn();
    const { item, root } = await renderItem(add);
    expect(item.getAttribute("role")).toBe("button");
    expect(item.tabIndex).toBe(0);
    expect(item.getAttribute("aria-label")).toBe("Add Source to the canvas");
    expect(item.getAttribute("draggable")).toBe("true");
    for (const key of ["Enter", " ", "a"]) {
      await act(async () => item.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true })));
    }
    expect(add).toHaveBeenCalledTimes(2);
    await act(async () => root.unmount());
  });

  it("adds once when a key is held down", async () => {
    const add = vi.fn();
    const { item, root } = await renderItem(add);
    for (const repeat of [false, true, true]) {
      await act(async () => item.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", repeat, bubbles: true })));
    }
    expect(add).toHaveBeenCalledTimes(1);
    await act(async () => root.unmount());
  });

  it("ignores keys pressed on a nested control", async () => {
    const add = vi.fn();
    const { item, root } = await renderItem(add);
    await act(async () => item.querySelector("span")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    expect(add).not.toHaveBeenCalled();
    await act(async () => root.unmount());
  });

  it("adds nothing when no keyboard path is available", async () => {
    const { item, root } = await renderItem(undefined);
    expect(item.getAttribute("role")).toBeNull();
    expect(item.hasAttribute("tabindex")).toBe(false);
    await act(async () => root.unmount());
  });
});
