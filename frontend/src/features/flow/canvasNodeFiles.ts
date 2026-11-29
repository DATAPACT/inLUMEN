/**
 * Reads the file lists that canvas nodes carry in their data.
 * Pure functions: they do not upload, fetch or change files; they only inspect
 * node data and file entries.
 */
import type { Node } from 'reactflow';

const CODEGEN_RUNTIME_FILENAMES = new Set([
  "main.py",
  "requirements.txt",
  "inlumen.task.json",
  "node-manifest.json",
  "validation-report.json",
]);

const isCodegenRuntimeFile = (filename: unknown) => {
  const normalized = String(filename || "").trim();
  const lower = normalized.toLowerCase();
  return CODEGEN_RUNTIME_FILENAMES.has(lower)
    || lower.startsWith("dockerfile.")
    || [".py", ".pyi", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".tsx"]
      .some((suffix) => lower.endsWith(suffix));
};

const nodeFiles = (node: Node): Array<{ filename?: string; name?: string } | string> => {
  const raw = Array.isArray(node.data?.file_buckets)
    ? node.data.file_buckets
    : Array.isArray(node.data?.files)
      ? node.data.files
      : [];
  return raw as Array<{ filename?: string; name?: string } | string>;
};

/**
 * True when any node has an attached file that is not generated runtime code
 * (main.py, requirements.txt, manifests, Dockerfile.* or code by extension).
 * Reads data.file_buckets, or data.files when there are no buckets.
 */
export const hasUploadedSampleData = (nodes: Node[]) =>
  nodes.some((node) =>
    nodeFiles(node).some((file) => {
      const filename = typeof file === "string" ? file : file.filename || file.name;
      return Boolean(filename && !isCodegenRuntimeFile(filename));
    }),
  );

/**
 * Turn a file entry into a JSON-safe reference for a saved version: a string, or an
 * object with filename and, when present, bucket, role and snapshot location.
 * A File object becomes its name only (the content is not kept). Returns null when no name is found.
 */
export const getSnapshotFileRef = (file: unknown) => {
  if (typeof file === "string") return file;
  if (typeof File !== "undefined" && file instanceof File) return file.name;
  if (file && typeof file === "object") {
    const entry = file as { filename?: unknown; name?: unknown; bucket?: unknown; role?: unknown; snapshot_bucket?: unknown; snapshot_object?: unknown };
    const filename = typeof entry.filename === "string"
      ? entry.filename
      : typeof entry.name === "string"
        ? entry.name
        : "";
    if (!filename) return null;
    const bucket = typeof entry.bucket === "string" && entry.bucket.trim()
      ? entry.bucket.trim()
      : undefined;
    const role = entry.role === "code" || entry.role === "data" ? entry.role : undefined;
    return { filename, ...(bucket ? { bucket } : {}), ...(role ? { role } : {}),
      ...(typeof entry.snapshot_bucket === "string" && typeof entry.snapshot_object === "string"
        ? { snapshot_bucket: entry.snapshot_bucket, snapshot_object: entry.snapshot_object } : {}) };
  }
  return null;
};
