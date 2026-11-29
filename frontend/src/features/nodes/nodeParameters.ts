/**
 * Read helpers for the parameter map stored on a node.
 * Pure functions: they do not modify the map or call the API.
 */
import { OUTPUT_ARTIFACTS_PARAMETER, type OutputArtifactDeclaration } from '@/features/nodes/outputArtifacts';

/** Parameters of a node, keyed by parameter name. Values are not validated. */
export type NodeParamMap = Record<string, unknown>;

/**
 * Output artifact declarations from the node parameters.
 * Entries without a string `port` and `filename` are dropped; a missing or
 * non-array value gives an empty list.
 */
export const declaredOutputArtifacts = (param: NodeParamMap): OutputArtifactDeclaration[] => {
  const value = param[OUTPUT_ARTIFACTS_PARAMETER];
  return Array.isArray(value)
    ? value.filter((item): item is OutputArtifactDeclaration => (
      Boolean(item) && typeof item === "object"
      && typeof (item as OutputArtifactDeclaration).port === "string"
      && typeof (item as OutputArtifactDeclaration).filename === "string"
    ))
    : [];
};
