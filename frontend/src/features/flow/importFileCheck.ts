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

export type MissingFile = { node_id: string; label: string; filename: string };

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
    const names = new Set(missing.filter((item) => item.node_id === node.id).map((item) => item.filename));
    if (names.size === 0) return node;
    const keep = (files: NodeFileReference[]) => files.filter((file) => !names.has(getNodeFileName(file)));
    const data = { ...(node.data ?? {}) };
    if (Array.isArray(data.files)) data.files = keep(data.files as NodeFileReference[]);
    if (Array.isArray(data.file_buckets)) data.file_buckets = keep(data.file_buckets as NodeFileReference[]);
    return { ...node, data };
  });
}

/** One sentence for the import message, or '' when no file was left out. */
export function missingFilesMessage(missing: MissingFile[]): string {
  if (missing.length === 0) return '';
  const byStep = new Map<string, string[]>();
  for (const item of missing) byStep.set(item.label, [...(byStep.get(item.label) ?? []), item.filename]);
  const steps = Array.from(byStep, ([label, files]) => `${label} (${files.join(', ')})`).join('; ');
  return ` These files are not in this installation and were left out: ${steps}. Upload them again.`;
}
