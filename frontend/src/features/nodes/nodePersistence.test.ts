import { describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/apiFetch";
import { deleteNodeSecret, readNodeFile, updateNodePropertiesInBackend, updateNodeTextFile, uploadNodeFile } from "./nodePersistence";

vi.mock("@/lib/apiFetch", () => ({ apiFetch: vi.fn() }));

describe("file persistence in authenticated workspaces", () => {
  const ref = { filename: "real.csv", bucket: "files-ws-opaque-1-hash", snapshot_bucket: "pipeline-snapshots-ws-opaque", snapshot_object: "old/real.csv" };
  it("reads by node ID so the backend resolves the current immutable snapshot", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response("actual bytes"));
    await readNodeFile("1", ref);
    const [url] = vi.mocked(apiFetch).mock.lastCall!;
    expect(String(url)).toContain("container_id=1&filename=real.csv");
    expect(String(url)).not.toContain("files-ws");
  });
  it("edits the node live bucket and returns its new canonical reference", async () => {
    const canonical = { filename: ref.filename, bucket: ref.bucket };
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response(JSON.stringify({ file_reference: canonical })));
    expect(await updateNodeTextFile("1", ref, "new bytes")).toEqual({ file_reference: canonical });
    const [, init] = vi.mocked(apiFetch).mock.lastCall!;
    expect(JSON.parse(String(init?.body))).toEqual({ container_id: "1", filename: ref.filename, content: "new bytes" });
  });
  it("preserves the upload response without deriving a bucket from a node ID", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response(JSON.stringify({ file_reference: ref })));
    expect(await uploadNodeFile("1", new File(["bytes"], ref.filename), "data")).toEqual({ file_reference: ref });
  });
});

describe("save failures reach the caller", () => {
  it("rejects with the server message when step properties are not saved", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response(JSON.stringify({ error: "Label is too long" }), { status: 422 }));
    await expect(updateNodePropertiesInBackend("1", { label: "x" })).rejects.toThrow("Label is too long");
  });
  it("rejects with the status when the answer has no message", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response("gateway", { status: 502 }));
    await expect(updateNodePropertiesInBackend("1", { label: "x" })).rejects.toThrow("(502)");
  });
  it("rejects when the request itself fails", async () => {
    vi.mocked(apiFetch).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(updateNodePropertiesInBackend("1", { label: "x" })).rejects.toThrow("Failed to fetch");
  });
  it("resolves when the save succeeds", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response("{}"));
    await expect(updateNodePropertiesInBackend("1", { label: "x" })).resolves.toBeUndefined();
  });
  it("treats a secret that was never stored as removed, and rejects other failures", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response("{}", { status: 404 }));
    await expect(deleteNodeSecret("1", "API_KEY")).resolves.toBeUndefined();
    vi.mocked(apiFetch).mockResolvedValueOnce(new Response("{}", { status: 500 }));
    await expect(deleteNodeSecret("1", "API_KEY")).rejects.toThrow("Could not remove secret API_KEY (500)");
  });
});
