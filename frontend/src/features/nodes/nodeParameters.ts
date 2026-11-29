import { OUTPUT_ARTIFACTS_PARAMETER, type OutputArtifactDeclaration } from '@/features/nodes/outputArtifacts';

export type NodeParamMap = Record<string, unknown>;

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
