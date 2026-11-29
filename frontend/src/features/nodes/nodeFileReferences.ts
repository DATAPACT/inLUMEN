import {
  getNodeFileName,
  isBrowserFile,
  type NodeFileReference,
  type NodeFileRole,
} from '@/features/nodes/nodeSchema';

export const normalizeFileReferences = (value: unknown): NodeFileReference[] => {
  if (!Array.isArray(value)) return [];
  return value.filter((file): file is NodeFileReference => {
    return getNodeFileName(file as NodeFileReference).length > 0;
  });
};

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

export const withNodeFileRole = (
  file: NodeFileReference,
  role: NodeFileRole,
): NodeFileReference => {
  if (typeof file === "string" || isBrowserFile(file)) {
    return { filename: getNodeFileName(file), role };
  }
  return { ...file, role };
};
