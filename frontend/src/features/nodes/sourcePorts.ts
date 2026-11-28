/**
 * Port layout for a Source node that publishes each data file on its own port.
 * Pure helper: it does not change the node or the canvas; callers store the result.
 */
import { dataFilenames, filePortIds } from '@/features/flow/portTypes';
import type { NodePorts } from '@/features/nodes/nodeSchema';

/**
 * Output ports of a Source that publishes each data file on its own port.
 * Code files and manifests get no port. Port ids come from the file names and
 * are made unique; the Source has no input ports.
 */
export const separateSourcePorts = (files: unknown): NodePorts => {
  const names = dataFilenames(files);
  return {
    inputs: [],
    outputs: filePortIds(names).map((id, index) => ({
      id,
      name: id,
      type: "any",
      required: false,
      description: `File ${names[index]}.`,
    })),
  };
};
