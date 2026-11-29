import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useRevokeObjectUrlsOnUnmount } from "@/lib/useRevokeObjectUrlsOnUnmount";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const Harness = ({ urls }: { urls: string[] }) => {
  useRevokeObjectUrlsOnUnmount(urls);
  return null;
};

describe("useRevokeObjectUrlsOnUnmount", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("revokes the URLs of the last render when the component unmounts", async () => {
    const revoke = vi.fn();
    Object.defineProperty(URL, "revokeObjectURL", { value: revoke, configurable: true, writable: true });
    const root = createRoot(document.createElement("div"));

    await act(async () => root.render(<Harness urls={[]} />));
    await act(async () => root.render(<Harness urls={["blob:a", "blob:b"]} />));
    expect(revoke).not.toHaveBeenCalled();

    await act(async () => root.unmount());
    expect(revoke.mock.calls.map(([url]) => url)).toEqual(["blob:a", "blob:b"]);
  });
});
