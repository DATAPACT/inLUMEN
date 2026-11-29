import { afterEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import {
  PROJECT_IR_SCHEMA_VERSION,
  createProjectDocument,
  projectDocumentToGraph,
  type ProjectDocument,
} from "@/features/flow/projectIr";

// Frozen documents. Do not regenerate them to make a test pass: a saved
// Project JSON from 1.0.0 must still import and export the same way in 1.x.
const fixture = (name: string): unknown => JSON.parse(readFileSync(
  resolve(process.cwd(), "src/features/flow/__fixtures__", name),
  "utf8",
));

describe("Project JSON compatibility", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("imports the frozen inlumen.project@2 document and writes it back unchanged", () => {
    const saved = fixture("project-v2.json") as ProjectDocument;
    expect(saved.schema_version).toBe(PROJECT_IR_SCHEMA_VERSION);
    vi.useFakeTimers();
    vi.setSystemTime(new Date(saved.project.exported_at));

    const written = createProjectDocument(projectDocumentToGraph(saved), {
      name: saved.project.name,
      description: saved.project.description,
    });

    expect(written).toEqual(saved);
  });

  it("imports the frozen unversioned legacy document into an inlumen.project@2 export", () => {
    const graph = projectDocumentToGraph(fixture("project-legacy.json"));
    const written = createProjectDocument(graph, { name: "Legacy" });

    expect(written.schema_version).toBe(PROJECT_IR_SCHEMA_VERSION);
    expect(written.pipeline.nodes.map((node) => [node.id, node.kind, node.template.name])).toEqual([
      ["orders", "source", "File"],
      ["summary", "task", "Blank Task"],
      ["report", "destination", "Custom"],
    ]);
    expect(written.pipeline.nodes[1]).toMatchObject({
      implementation: { kind: "python" },
      parameters: { currency: "EUR" },
    });
    // Edges without handles get the default ports of their nodes.
    expect(written.pipeline.connections).toEqual([
      { id: "e1", from: { node: "orders", port: "data" }, to: { node: "summary", port: "input" } },
      { id: "e2", from: { node: "summary", port: "output" }, to: { node: "report", port: "data" } },
    ]);

    // The written document is stable: importing it again gives the same export.
    expect(createProjectDocument(projectDocumentToGraph(written), { name: "Legacy" }).pipeline)
      .toEqual(written.pipeline);
  });
});
