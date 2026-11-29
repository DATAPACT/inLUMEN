import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

import { ErrorBoundary } from "@/components/ErrorBoundary";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const Broken = () => {
  throw new Error("render failed with private detail");
};

describe("ErrorBoundary", () => {
  it("shows its children when nothing fails", async () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => root.render(<ErrorBoundary><p>Editor content</p></ErrorBoundary>));
    expect(container.textContent).toBe("Editor content");
    expect(container.querySelector('[role="alert"]')).toBeNull();
    await act(async () => root.unmount());
  });

  it("replaces a failed editor with a recovery message and a reload button", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const reload = vi.fn();
    const location = window.location;
    Object.defineProperty(window, "location", { configurable: true, value: { ...location, reload } });
    // React in development reports the thrown error to the window; keep the test output clean.
    const silence = (event: ErrorEvent) => event.preventDefault();
    window.addEventListener("error", silence);
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      await act(async () => root.render(<ErrorBoundary><Broken /></ErrorBoundary>));
      const alert = container.querySelector('[role="alert"]');
      expect(alert?.querySelector("h1")?.textContent).toBe("The editor could not be displayed");
      expect(alert?.textContent).toContain("Your saved pipeline and browser drafts have been kept.");
      // The log names the error type only, not its message.
      expect(consoleError).toHaveBeenCalledWith("Editor rendering failed", "Error");
      expect(JSON.stringify(consoleError.mock.calls.filter(([first]) => first === "Editor rendering failed"))).not.toContain("private detail");
      const button = [...container.querySelectorAll("button")].find((item) => item.textContent === "Reload editor");
      await act(async () => button?.click());
      expect(reload).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => root.unmount());
      Object.defineProperty(window, "location", { configurable: true, value: location });
      window.removeEventListener("error", silence);
    }
  });
});
