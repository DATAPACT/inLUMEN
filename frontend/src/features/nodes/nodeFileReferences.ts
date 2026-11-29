/**
 * Helpers that clean and convert the file references stored on a node.
 * Pure functions: they do not upload files or call the API; callers pass in
 * the backend response.
 */
import {
  getNodeFileName,
  isBrowserFile,
  type NodeFileReference,
  type NodeFileRole,
} from '@/features/nodes/nodeSchema';

/** File references with a non-empty name; a non-array value gives an empty list. */
export const normalizeFileReferences = (value: unknown): NodeFileReference[] => {
  if (!Array.isArray(value)) return [];
  return value.filter((file): file is NodeFileReference => {
    return getNodeFileName(file as NodeFileReference).length > 0;
  });
};

/**
 * The stored reference (filename, bucket, role) from an upload or update response.
 * Throws if the response has no reference with a bucket and a file name.
 */
export const uploadedFileReference = (
  result: { file_reference?: NodeFileReference } | null,
  role: NodeFileRole,
): NodeFileReference => {
  const ref = result?.file_reference;
  if (!ref || typeof ref !== "object" || !("bucket" in ref) || !ref.bucket || !getNodeFileName(ref)) {
    throw new Error("The backend did not return a canonical file reference.");
  }
  return { filename: getNodeFileName(ref), bucket: ref.bucket, role };
};

/**
 * A copy of the reference with the given role. A plain name or a browser File
 * becomes an object with only `filename` and `role`.
 */
export const withNodeFileRole = (
  file: NodeFileReference,
  role: NodeFileRole,
): NodeFileReference => {
  if (typeof file === "string" || isBrowserFile(file)) {
    return { filename: getNodeFileName(file), role };
  }
  return { ...file, role };
};
