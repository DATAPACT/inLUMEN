import { apiFetch } from '@/lib/apiFetch';
import { INLUMEN_API_URL } from '@/config/api';
import { getNodeFileName, type NodeFileReference } from '@/features/nodes/nodeSchema';

/**
 * File references of an imported design that are not in this installation.
 *
 * A Project JSON keeps the files of its steps as references (bucket and file
 * name), not as contents. Exported on another installation, these files are
 * not here, and a version cannot be saved with them. Before an import changes
 * anything, the canvas asks the backend which files are missing and leaves
 * those references out; the import message names them.
 */

/**
 * `bucket` is the bucket the backend looked in; `default_bucket` is true when
 * that is the step's own bucket, which a reference without a bucket resolves
 * to. `subpipeline` names the sub-pipeline step for a file inside a reusable
 * pipeline; such files are named in the message but not changed here.
 */
export type MissingFile = {
  node_id: string;
  label: string;
  filename: string;
  bucket?: string;
  default_bucket?: boolean;
  subpipeline?: string;
};

type ImportedNode = { id: string; data?: Record<string, unknown> };

const fileList = (data: Record<string, unknown> | undefined, key: 'files' | 'file_buckets') =>
  (Array.isArray(data?.[key]) ? data?.[key] : []) as NodeFileReference[];

const hasFiles = (node: ImportedNode) =>
  fileList(node.data, 'files').length > 0 || fileList(node.data, 'file_buckets').length > 0;

/** Asks the backend which files of the nodes are missing. Throws when it cannot tell. */
export async function findMissingFiles(nodes: ImportedNode[]): Promise<MissingFile[]> {
  const withFiles = nodes.filter(hasFiles);
  if (withFiles.length === 0) return [];
  const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/file-check`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ graph: { nodes: withFiles, edges: [] } }),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof result.error === 'string' ? ` ${result.error}` : '';
    throw new Error(`The files of the imported steps could not be checked (${response.status}). Nothing was changed.${detail}`);
  }
  return Array.isArray(result.missing) ? result.missing as MissingFile[] : [];
}

/** The nodes without the missing file references. */
export function withoutMissingFiles<T extends ImportedNode>(nodes: T[], missing: MissingFile[]): T[] {
  if (missing.length === 0) return nodes;
  return nodes.map((node) => {
    const own = missing.filter((item) => item.node_id === node.id && !item.subpipeline);
    if (own.length === 0) return node;
    // A file is the missing one only when its name and its bucket match, so a
    // file of the same name in another bucket of the step is kept.
    const isMissing = (file: NodeFileReference) => {
      const bucket = typeof file === 'object' && file && 'bucket' in file && typeof file.bucket === 'string' && file.bucket.trim()
        ? file.bucket.trim().toLowerCase()
        : null;
      return own.some((item) => item.filename === getNodeFileName(file)
        && (bucket === null ? item.default_bucket !== false : !item.bucket || item.bucket === bucket));
    };
    const keep = (files: NodeFileReference[]) => files.filter((file) => !isMissing(file));
    const data = { ...(node.data ?? {}) };
    if (Array.isArray(data.files)) data.files = keep(data.files as NodeFileReference[]);
    if (Array.isArray(data.file_buckets)) data.file_buckets = keep(data.file_buckets as NodeFileReference[]);
    return { ...node, data };
  });
}

/** One sentence for the import message, or '' when no file was left out. */
export function missingFilesMessage(missing: MissingFile[]): string {
  const list = (items: MissingFile[]) => {
    const byStep = new Map<string, string[]>();
    for (const item of items) {
      const step = item.subpipeline ? `${item.label} in ${item.subpipeline}` : item.label;
      byStep.set(step, [...(byStep.get(step) ?? []), item.filename]);
    }
    return Array.from(byStep, ([step, files]) => `${step} (${files.join(', ')})`).join('; ');
  };
  const own = missing.filter((item) => !item.subpipeline);
  const nested = missing.filter((item) => item.subpipeline);
  return (own.length > 0 ? ` These files are not in this installation and were left out: ${list(own)}. Upload them again.` : '')
    + (nested.length > 0 ? ` These files of sub-pipelines are not in this installation: ${list(nested)}.` : '');
}
