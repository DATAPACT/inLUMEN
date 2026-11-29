import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/apiFetch";
import { findMissingFiles, missingFilesMessage, withoutMissingFiles } from "./importFileCheck";

vi.mock("@/lib/apiFetch", () => ({ apiFetch: vi.fn() }));

const response = (status: number, body: unknown) =>
  ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;

const nodes = [
  { id: "orders", data: { label: "Orders CSV", files: [{ filename: "orders.csv", bucket: "files-step-id-orders" }, "notes.txt"] } },
  { id: "out", data: { label: "Output" } },
];

describe("files of an imported design that are not in this installation", () => {
  beforeEach(() => vi.mocked(apiFetch).mockReset());

  it("asks the backend only for steps with files", async () => {
    vi.mocked(apiFetch).mockResolvedValue(response(200, { missing: [{ node_id: "orders", label: "Orders CSV", filename: "orders.csv" }] }));
    const missing = await findMissingFiles(nodes);
    expect(missing).toEqual([{ node_id: "orders", label: "Orders CSV", filename: "orders.csv" }]);
    const body = JSON.parse(String(vi.mocked(apiFetch).mock.calls[0][1]?.body));
    expect(body.graph.nodes.map((node: { id: string }) => node.id)).toEqual(["orders"]);

    vi.mocked(apiFetch).mockClear();
    expect(await findMissingFiles([nodes[1]])).toEqual([]);
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("stops the import when the check fails", async () => {
    vi.mocked(apiFetch).mockResolvedValue(response(503, { error: "The file storage could not be read to check the files." }));
    await expect(findMissingFiles(nodes)).rejects.toThrow("could not be checked (503). Nothing was changed.");
  });

  it("leaves out only the missing references and names them", () => {
    const missing = [{ node_id: "orders", label: "Orders CSV", filename: "orders.csv" }];
    const [orders, out] = withoutMissingFiles(nodes, missing);
    expect(orders.data.files).toEqual(["notes.txt"]);
    expect(out).toBe(nodes[1]);
    expect(withoutMissingFiles(nodes, [])).toBe(nodes);
    expect(missingFilesMessage(missing)).toBe(" These files are not in this installation and were left out: Orders CSV (orders.csv). Upload them again.");
    expect(missingFilesMessage([])).toBe("");
  });

  it("keeps a file of the same name in another bucket of the step", () => {
    const step = { id: "orders", data: { label: "Orders", files: [
      { filename: "data.csv", bucket: "files-step-id-orders" },
      { filename: "data.csv", bucket: "pipeline-version-file-snapshots" },
      "data.csv",
    ] } };
    const [kept] = withoutMissingFiles([step], [
      { node_id: "orders", label: "Orders", filename: "data.csv", bucket: "files-step-id-orders", default_bucket: true },
    ]);
    expect(kept.data.files).toEqual([{ filename: "data.csv", bucket: "pipeline-version-file-snapshots" }]);
  });

  it("names files inside sub-pipelines without changing them", () => {
    const nested = [{ node_id: "inner", label: "Rules", filename: "rules.json", subpipeline: "Cleaning" }];
    const step = { id: "inner", data: { label: "Top", files: ["rules.json"] } };
    expect(withoutMissingFiles([step], nested)[0]).toBe(step);
    expect(missingFilesMessage(nested)).toBe(" These files of sub-pipelines are not in this installation: Rules in Cleaning (rules.json).");
  });
});
