import { dataFilenames, filePortIds } from '@/features/flow/portTypes';
import type { NodePorts } from '@/features/nodes/nodeSchema';

/** Output ports of a Source that publishes each data file on its own port. */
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
