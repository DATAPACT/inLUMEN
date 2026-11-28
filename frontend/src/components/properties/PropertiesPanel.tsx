import JSZip from 'jszip';
import { checkTaskPackages, importTaskPackages } from '@/features/flow/taskPackages';
import { TaskPackageHelp } from '@/components/properties/TaskPackageHelp';
import React, { useState, useEffect, useRef, useCallback } from 'react';
import { ReusablePipelineViewerDialog } from '@/components/subpipeline/ReusablePipelineViewerDialog';
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import {
  Eye,
  EyeOff,
  GitBranch,
  Loader2,
  Plus,
  Upload,
  Wand2,
  X,
} from 'lucide-react';
import { toast } from "sonner";
import { reportNodePropertySaveError, reportSecretRemovalError } from "@/components/properties/propertyErrors";
import { FilePreviewDialog, PreviewType } from '@/components/properties/FilePreviewDialog';
import { TaskOutputsEditor } from '@/components/properties/TaskOutputsEditor';
import { OUTPUT_ARTIFACTS_PARAMETER, type OutputArtifactDeclaration } from '@/features/nodes/outputArtifacts';
import { NodeRunOutputs } from '@/components/runs/NodeRunOutputs';
import {
  FILES_AS_COLLECTION,
  FILES_AS_PARAMETER,
  FILES_AS_SEPARATE,
  dataFilenames,
  filePortIds,
  filesAs,
  type FilesAs,
} from '@/features/flow/portTypes';
import { ChatbotConfig } from '@/features/chat/chatbotService';
import {
  normalizeType,
  getStepTypeLabel,
  pickBackendUpdatableProps,
  StepType,
  normalizeNodePorts,
  normalizeSecretParamKeys,
  isSensitiveParameterName,
  withoutSensitiveParameterValues,
  getNodeFileName,
  getNodeFileRole,
  isBrowserFile,
  typeHasContent,
  typeHasFiles,
  isImagePreviewName,
  isTextPreviewName,
  isTextPreviewFile,
  NodeFileReference,
  NodeFileRole,
  GeneratedArtifact,
  NodePorts,
} from '@/features/nodes/nodeSchema';
import {
  nodeSupportsInputFiles,
  taskImplementationMigrationError,
  taskImplementationStatus,
} from '@/features/nodes/propertyPanelPolicy';
import {
  defaultParametersForTemplate,
  defaultTemplateForType,
  findTemplateForType,
  templateOptionsForType,
} from '@/features/nodes/templateCatalog';
import { PluginStepSettings } from '@/components/plugins/PluginStepSettings';
import { usePluginRegistry } from '@/features/plugins/pluginRegistry';
import { pluginIdFromTemplate } from '@/features/plugins/pluginTemplates';
import {
  readNodeFile,
  removeNodeFile,
  generateNodeScript,
  deleteNodeSecret,
  fetchConfiguredNodeSecrets,
  storeNodeSecret,
  updateNodeTextFile,
  updateNodePropertiesInBackend,
  uploadNodeFile,
} from '@/features/nodes/nodePersistence';
import { Node } from 'reactflow';
import type { ValidationIssue } from '@/features/flow/flowValidation';
import {
  publicPortsForSubpipeline,
  type SubpipelineDefinition,
  type SubpipelineInterface,
  type SubpipelineReference,
} from '@/features/flow/subpipeline';
import {
  attachReusablePipeline,
  fetchReusablePipelines,
  previewReusablePipelineAttachment,
  type ReusablePipelineAttachment,
  type ReusablePipelineSummary,
  type ReusablePipelineDefinition,
} from '@/features/flow/subpipelinePersistence';

type NodeParamMap = Record<string, unknown>;
const FLOW_PARAMETER_KEYS = new Set(["expression", "max_concurrency", "failure_policy"]);
const USER_PARAMETER_NAME_PATTERN = /^[A-Za-z_][A-Za-z0-9_.-]*$/;
const USER_CODE_FILE_PATTERN = /^[^/\\]+$/;

export type PropertyNodeData = {
  label?: string;
  description?: string;
  type?: StepType | string;
  content?: string;
  files?: NodeFileReference[];
  has_files?: string;
  param?: NodeParamMap;
  secret_params?: string[];
  ports?: Partial<NodePorts>;
  template_label?: string;
  template?: { id: string; name: string; version?: number };
  definition_id?: string;
  definition_version?: number;
  implementation?: Record<string, unknown>;
  configuration_status?: "unconfigured" | "valid" | "invalid";
  generated_artifact?: GeneratedArtifact;
  validation_issues?: ValidationIssue[];
  connected_ports?: { inputs?: string[]; outputs?: string[] };
  subpipeline?: {
    version?: number;
    expanded?: boolean;
    reference?: SubpipelineReference;
    interface?: SubpipelineInterface;
    resolved_graph?: { nodes: unknown[]; edges: unknown[] };
    graph?: { nodes: unknown[]; edges: unknown[] }; // v1 compatibility only
    resolution_error?: string;
  };
  [key: string]: unknown;
};

const normalizeFileReferences = (value: unknown): NodeFileReference[] => {
  if (!Array.isArray(value)) return [];
  return value.filter((file): file is NodeFileReference => {
    return getNodeFileName(file as NodeFileReference).length > 0;
  });
};

const uploadedFileReference = (
  result: { file_reference?: NodeFileReference } | null,
  role: NodeFileRole,
): NodeFileReference => {
  const ref = result?.file_reference;
  if (!ref || typeof ref !== "object" || !("bucket" in ref) || !ref.bucket || !getNodeFileName(ref)) {
    throw new Error("The backend did not return a canonical file reference.");
  }
  return { filename: getNodeFileName(ref), bucket: ref.bucket, role };
};

const withNodeFileRole = (
  file: NodeFileReference,
  role: NodeFileRole,
): NodeFileReference => {
  if (typeof file === "string" || isBrowserFile(file)) {
    return { filename: getNodeFileName(file), role };
  }
  return { ...file, role };
};

const InspectorSection = ({
  id,
  title,
  description,
  status,
  children,
}: {
  id?: string;
  title: string;
  description?: string;
  status?: "error" | "warning";
  children: React.ReactNode;
}) => (
  <section
    id={id}
    className={cn(
      "scroll-mt-4 space-y-3 rounded-lg border bg-muted/10 p-3",
      status === "error"
        ? "border-destructive/60 bg-destructive/5"
        : status === "warning"
          ? "border-amber-500/60 bg-amber-500/5"
          : "border-border",
    )}
  >
    <div>
      <h3 className="text-sm font-semibold">{title}</h3>
      {description && (
        <p className="mt-1 text-xs text-muted-foreground">{description}</p>
      )}
    </div>
    {children}
  </section>
);

const declaredOutputArtifacts = (param: NodeParamMap): OutputArtifactDeclaration[] => {
  const value = param[OUTPUT_ARTIFACTS_PARAMETER];
  return Array.isArray(value)
    ? value.filter((item): item is OutputArtifactDeclaration => (
      Boolean(item) && typeof item === "object"
      && typeof (item as OutputArtifactDeclaration).port === "string"
      && typeof (item as OutputArtifactDeclaration).filename === "string"
    ))
    : [];
};

interface PropertiesPanelProps {
  selectedNode: Node<PropertyNodeData> | null;
  onNodeUpdate: (
    id: string,
    data: PropertyNodeData,
    options?: { remapSubpipeline?: boolean },
  ) => void;
  onRemoveNode?: (nodeId: string) => void;
  onGenerateCode?: (nodeId: string) => void;
  activeChatbotConfig?: ChatbotConfig | null;
  className?: string;
}


/** Output ports of a Source that publishes each data file on its own port. */
const separateSourcePorts = (files: unknown): NodePorts => {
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

export function PropertiesPanel({
  selectedNode,
  onNodeUpdate,
  onRemoveNode,
  onGenerateCode,
  activeChatbotConfig,
  className,
}: PropertiesPanelProps) {
  const nodeType: StepType = normalizeType(selectedNode?.data?.type ?? selectedNode?.type);
  const canManageFiles = typeHasFiles(nodeType);
  // Code is a Task concern. Sources and Destinations are connectivity boundaries
  // whose adapters are resolved when the runnable bundle is assembled.
  const canManageImplementation = nodeType === "task";
  const canGenerateScript = canManageImplementation;

  const [label, setLabel] = useState('');
  const [description, setDescription] = useState('');

  // Sources own run input files; Tasks own a minimal Python implementation.
  const [files, setFiles] = useState<NodeFileReference[]>([]);
  const codeFileInputRef = useRef<HTMLInputElement>(null);
  const dataFileInputRef = useRef<HTMLInputElement>(null);

  // Parameters belong to the node inspector, never to separate graph nodes.
  const [param, setParam] = useState<NodeParamMap>({});
  const [secretParamKeys, setSecretParamKeys] = useState<string[]>([]);
  const [secretDrafts, setSecretDrafts] = useState<Record<string, string>>({});
  const [configuredSecretParams, setConfiguredSecretParams] = useState<Set<string>>(
    () => new Set(),
  );
  const [newParameterName, setNewParameterName] = useState("");
  const parameterToFocus = useRef<string | null>(null);
  const [revealedSecretParams, setRevealedSecretParams] = useState<Set<string>>(
    () => new Set(),
  );
  const [ports, setPorts] = useState<NodePorts>(() => normalizeNodePorts(undefined, nodeType));
  const [reusablePipelines, setReusablePipelines] = useState<ReusablePipelineSummary[]>([]);
  const [isReusableViewerOpen, setIsReusableViewerOpen] = useState(false);
  const [selectedReusablePipeline, setSelectedReusablePipeline] = useState("");
  const [isLoadingReusablePipelines, setIsLoadingReusablePipelines] = useState(false);
  const [pendingAttachment, setPendingAttachment] = useState<ReusablePipelineAttachment | null>(null);
  const [isAttachmentReviewOpen, setIsAttachmentReviewOpen] = useState(false);
  const [isAttachingReusablePipeline, setIsAttachingReusablePipeline] = useState(false);
  const [attachmentInputMapping, setAttachmentInputMapping] = useState<Record<string, string>>({});
  const [attachmentOutputMapping, setAttachmentOutputMapping] = useState<Record<string, string>>({});
  const currentTemplate = String(
    selectedNode?.data?.template?.name
      || selectedNode?.data?.template_label
      || defaultTemplateForType(nodeType),
  );
  const canManageInputFiles = nodeSupportsInputFiles(nodeType, currentTemplate);
  const pluginRegistry = usePluginRegistry();
  const activePluginId = pluginIdFromTemplate(currentTemplate);
  const activePlugin = activePluginId
    ? pluginRegistry.plugins.find((plugin) => plugin.id === activePluginId)
    : undefined;
  // Plugin steps are created from the palette; the inspector only configures them.
  const showPluginSection = Boolean(activePluginId);
  // A plugin-backed Task runs the managed plugin adapter, not uploaded code.
  const showTaskImplementation = canManageImplementation && !activePluginId;
  const editableParamEntries: Array<[string, unknown]> = Object.entries(param).filter(([key]) => (
    key !== "model_plan" && key !== OUTPUT_ARTIFACTS_PARAMETER
    && !(nodeType === "flow" && FLOW_PARAMETER_KEYS.has(key))
  ));
  const templateOptions = templateOptionsForType(nodeType, currentTemplate);
  const showTemplateSelector = templateOptions.length > 1;
  const templateGroups = Array.from(new Set(templateOptions.map((option) => option.category)))
    .map((category) => ({
      category,
      options: templateOptions.filter((option) => option.category === category),
    }));
  const connectorTemplateGroups = templateGroups
    .map((group) => ({
      ...group,
      options: group.options.filter((option) => [
        "Custom",
        "File",
        "Folder",
        "Database",
        "Object Storage",
        "REST API",
        "Kafka",
      ].includes(option.value)),
    }))
    .filter((group) => group.options.length > 0);
  const indexedCodeFiles = files
    .map((file, index) => ({ file, index }))
    .filter(({ file }) => getNodeFileRole(file) === "code");
  const indexedDataFiles = files
    .map((file, index) => ({ file, index }))
    .filter(({ file }) => getNodeFileRole(file) === "data");
  const activeNodeIdRef = useRef<string | null>(selectedNode?.id ?? null);
  // The canvas attaches connected_ports to the node it displays; node data
  // written back by the inspector lacks it until connections change again.
  const lastConnectedPorts = useRef<{ nodeId: string | null; ports: { inputs?: string[]; outputs?: string[] } }>({ nodeId: null, ports: {} });
  if (selectedNode?.data.connected_ports) {
    lastConnectedPorts.current = { nodeId: selectedNode.id, ports: selectedNode.data.connected_ports };
  }
  const connectedPorts = selectedNode?.data.connected_ports
    || (lastConnectedPorts.current.nodeId === selectedNode?.id ? lastConnectedPorts.current.ports : {});
  const latestSelectedNodeRef = useRef(selectedNode);
  latestSelectedNodeRef.current = selectedNode;
  const locallyProducedNodeDataRef = useRef(new WeakSet<object>());
  const onNodeUpdateRef = useRef(onNodeUpdate);

  useEffect(() => {
    onNodeUpdateRef.current = onNodeUpdate;
  }, [onNodeUpdate]);

  // preview/edit file dialog state
  const [previewFile, setPreviewFile] = useState<File | null>(null);
  const [previewFileName, setPreviewFileName] = useState('');
  const [previewContent, setPreviewContent] = useState('');
  const [previewType, setPreviewType] = useState<PreviewType>('text');
  const [isPreviewLoading, setIsPreviewLoading] = useState(false);
  const [canEditPreview, setCanEditPreview] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [editedContent, setEditedContent] = useState('');
  const [previewFileIndex, setPreviewFileIndex] = useState<number>(-1);
  const [isGeneratingScript, setIsGeneratingScript] = useState(false);

  // Debounce backend updates to avoid POST per keystroke
  const backendDebounceRef = useRef<number | null>(null);
  const debouncedUpdatePropertyToBackend = useCallback((nodeId: string, properties: Record<string, unknown>) => {
    if (backendDebounceRef.current) window.clearTimeout(backendDebounceRef.current);
    backendDebounceRef.current = window.setTimeout(() => {
      void updateNodePropertiesInBackend(nodeId, properties).catch(reportNodePropertySaveError);
    }, 300);
  }, []);

  useEffect(() => {
    return () => {
      if (backendDebounceRef.current) window.clearTimeout(backendDebounceRef.current);
    };
  }, []);

  // Enforce type-specific rules before persisting into node.data
  const pushNodeUpdate = (patch: Partial<PropertyNodeData>) => {
    const currentNode = latestSelectedNodeRef.current;
    if (!selectedNode || currentNode?.id !== selectedNode.id) return;

    // File requests finish asynchronously. Merge their patch into the current
    // node, so completion cannot restore properties captured before an edit.
    const next: PropertyNodeData = { ...currentNode.data, ...patch, type: nodeType };

    // Content is boundary metadata only for sources and destinations.
    if (!typeHasContent(nodeType)) {
      delete next.content;
    } else {
      if (next.content == null) next.content = "";
    }

    // Files are supported on every runtime node; has_files is internal/derived.
    if (!typeHasFiles(nodeType)) {
      delete next.files;
      delete next.has_files;
    } else {
      const filesArr = normalizeFileReferences(next.files);
      next.files = filesArr;
      next.has_files = filesArr.length > 0 ? "yes" : "no"; // internal
    }

    next.param = next.param && typeof next.param === "object" && !Array.isArray(next.param)
      ? next.param
      : {};
    next.secret_params = normalizeSecretParamKeys(next.secret_params, next.param);
    next.param = withoutSensitiveParameterValues(next.param, next.secret_params);
    if (nodeType === "source" && filesAs(next.param) === FILES_AS_SEPARATE) {
      // One output per data file: ports follow the attached files.
      const sourcePorts = separateSourcePorts(next.files);
      next.ports = sourcePorts;
      setPorts(sourcePorts);
    } else {
      next.ports = normalizeNodePorts(next.ports, nodeType);
    }

    // 1) update local reactflow node
    locallyProducedNodeDataRef.current.add(next);
    latestSelectedNodeRef.current = { ...currentNode, data: next };
    onNodeUpdateRef.current(selectedNode.id, next);

    // 2) update backend state (only allowed props)
    const backendProps = pickBackendUpdatableProps(selectedNode.id, next, nodeType);
    debouncedUpdatePropertyToBackend(selectedNode.id, backendProps);
  };

  useEffect(() => {
    const nextNodeId = selectedNode?.id ?? null;
    const nodeChanged = activeNodeIdRef.current !== nextNodeId;
    if (nodeChanged) {
      setRevealedSecretParams(new Set());
      setSecretDrafts({});
      setConfiguredSecretParams(new Set());
      setNewParameterName("");
      activeNodeIdRef.current = nextNodeId;
    }
    if (
      !nodeChanged
      && selectedNode
      && locallyProducedNodeDataRef.current.has(selectedNode.data)
    ) {
      return;
    }
    if (selectedNode) {
      setLabel(selectedNode.data.label || '');
      setDescription(selectedNode.data.description || '');

      // Runtime artifacts can be attached to any structural component.
      setFiles(typeHasFiles(nodeType) ? normalizeFileReferences(selectedNode.data.files) : []);

      const p = selectedNode.data.param;
      const nextParam = (p && typeof p === "object" && !Array.isArray(p))
        ? p as NodeParamMap
        : {};
      const nextSecrets = normalizeSecretParamKeys(selectedNode.data.secret_params, nextParam);
      const legacySecretDrafts = Object.fromEntries(nextSecrets
        .filter((key) => String(nextParam[key] ?? "").length > 0)
        .map((key) => [key, String(nextParam[key])]));
      const sanitizedParam = withoutSensitiveParameterValues(nextParam, nextSecrets);
      setParam(sanitizedParam);
      setSecretParamKeys(nextSecrets);
      setSecretDrafts(legacySecretDrafts);
      if (Object.keys(legacySecretDrafts).length > 0) {
        const sanitizedData = {
          ...selectedNode.data,
          param: sanitizedParam,
          secret_params: nextSecrets,
        };
        onNodeUpdateRef.current(selectedNode.id, sanitizedData);
        void updateNodePropertiesInBackend(
          selectedNode.id,
          pickBackendUpdatableProps(selectedNode.id, sanitizedData, nodeType),
        ).catch(reportNodePropertySaveError);
        void Promise.all(Object.entries(legacySecretDrafts).map(async ([key, value]) => {
          await storeNodeSecret(selectedNode.id, key, value);
          setConfiguredSecretParams((current) => new Set([...current, key]));
        })).catch((error) => {
          toast.error("Could not move a sensitive value to secure storage", {
            description: error instanceof Error ? error.message : "Unknown error",
          });
        });
      }
      setPorts(normalizeNodePorts(selectedNode.data.ports, nodeType));
    } else {
      setLabel('');
      setDescription('');
      setFiles([]);
      setParam({});
      setSecretParamKeys([]);
      setSecretDrafts({});
      setConfiguredSecretParams(new Set());
      setPorts(normalizeNodePorts(undefined, nodeType));
    }

    // reset preview dialog
    setPreviewFile(null);
    setPreviewFileName('');
    setPreviewContent('');
    setPreviewType('text');
    setIsPreviewLoading(false);
    setCanEditPreview(false);
    setIsEditing(false);
    setEditedContent('');
    setPreviewFileIndex(-1);
  }, [selectedNode, nodeType]);

  useEffect(() => {
    if (!selectedNode?.id) return;
    let cancelled = false;
    void fetchConfiguredNodeSecrets(selectedNode.id)
      .then((names) => {
        if (!cancelled) {
          setConfiguredSecretParams((current) => new Set([...current, ...names]));
        }
      })
      .catch(() => {
        if (!cancelled) setConfiguredSecretParams(new Set());
      });
    return () => { cancelled = true; };
  }, [selectedNode?.id]);

  const selectedSubpipelinePipelineUid = selectedNode?.data.subpipeline?.reference?.pipeline_uid || "";

  useEffect(() => {
    if (nodeType !== "subpipeline" || !selectedNode?.id) return;
    let cancelled = false;
    setIsLoadingReusablePipelines(true);
    void fetchReusablePipelines()
      .then((pipelines) => {
        if (cancelled) return;
        setReusablePipelines(pipelines);
        setSelectedReusablePipeline(
          selectedSubpipelinePipelineUid,
        );
      })
      .catch((error) => {
        if (!cancelled) toast.error("Could not load reusable pipelines", {
          description: error instanceof Error ? error.message : "Unknown error",
        });
      })
      .finally(() => {
        if (!cancelled) setIsLoadingReusablePipelines(false);
      });
    return () => { cancelled = true; };
  }, [
    nodeType,
    selectedNode?.id,
    selectedSubpipelinePipelineUid,
  ]);

  const handleLabelChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setLabel(e.target.value);
    pushNodeUpdate({ label: e.target.value });
  };

  const handleDescriptionChange = (
    e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
  ) => {
    setDescription(e.target.value);
    pushNodeUpdate({ description: e.target.value });
  };

  const handleTemplateChange = (
    templateLabel: string,
    options: { replaceParameters?: boolean } = {},
  ) => {
    const template = findTemplateForType(nodeType, templateLabel);
    const nextPorts = normalizeNodePorts(template?.ports, nodeType);
    const connected = connectedPorts;
    const removesConnectedPort = (direction: keyof NodePorts) =>
      (connected[direction] || []).some((portId) =>
        !nextPorts[direction].some((port) => port.id === portId),
      );
    if (removesConnectedPort("inputs") || removesConnectedPort("outputs")) {
      toast.error("Template change would break connections", {
        description: "Disconnect or remap the affected connections before choosing this template.",
      });
      return;
    }
    const templateDefaults = defaultParametersForTemplate(nodeType, templateLabel);
    const nextParam = nodeType === "flow"
      ? {
          ...Object.fromEntries(Object.entries(param).filter(([key]) => !FLOW_PARAMETER_KEYS.has(key))),
          ...templateDefaults,
        }
      : options.replaceParameters
        // Switching tools: start from the new template's parameters and keep
        // only values the user already set for parameters with the same name.
        ? {
            ...templateDefaults,
            ...Object.fromEntries(Object.entries(param).filter(([key]) => key in templateDefaults && key !== "operation")),
          }
        : { ...templateDefaults, ...param };
    const nextSecretParams = Array.from(new Set([
      ...(options.replaceParameters ? [] : secretParamKeys),
      ...(template?.configurationFields || [])
        .filter((field) => field.secret)
        .map((field) => field.name),
    ])).filter((key) => key in nextParam);
    const replaceGenericFlowLabel = nodeType === "flow" && ["Flow", "Condition", "Parallel Map", "Collect"].includes(label);
    const nextLabel = replaceGenericFlowLabel ? (template?.label || templateLabel) : label;
    if (options.replaceParameters) {
      // Stored credentials are keyed by node + name. Never let a credential
      // entered for one tool be sent to another tool with a same-named secret.
      for (const key of new Set([...secretParamKeys, ...configuredSecretParams])) {
        if (selectedNode?.id) void deleteNodeSecret(selectedNode.id, key).catch(reportSecretRemovalError);
      }
      setConfiguredSecretParams(new Set());
      setSecretDrafts({});
      setRevealedSecretParams(new Set());
    }
    setPorts(nextPorts);
    setParam(nextParam);
    setSecretParamKeys(nextSecretParams);
    if (nextLabel !== label) setLabel(nextLabel);
    pushNodeUpdate({
      template_label: templateLabel,
      template: {
        id: template?.id || `custom.${templateLabel.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`,
        name: templateLabel,
      },
      ports: nextPorts,
      param: nextParam,
      secret_params: nextSecretParams,
      ...(nodeType === "flow" ? { label: nextLabel } : {}),
    });
  };

  const setFlowParameter = (key: string, value: unknown) => {
    const next = { ...param, [key]: value };
    setParam(next);
    pushNodeUpdate({ param: next, secret_params: secretParamKeys });
  };

  const applyReusablePipelineDefinition = (
    version: ReusablePipelineDefinition,
    options: { persist?: boolean } = {},
  ) => {
    const stableDefinition: SubpipelineDefinition = {
      version: 2,
      reference: version.reference,
      interface: version.interface,
      resolved_graph: version.graph,
      expanded: false,
    };
    const nextPorts = publicPortsForSubpipeline(stableDefinition);
    setPorts(nextPorts);
    setSelectedReusablePipeline(version.reference.pipeline_uid);
    if (options.persist !== false) {
      pushNodeUpdate({ ports: nextPorts, subpipeline: stableDefinition });
    } else if (selectedNode) {
      onNodeUpdate(selectedNode.id, {
        ...selectedNode.data,
        ports: nextPorts,
        subpipeline: stableDefinition,
      }, { remapSubpipeline: false });
    }
  };

  const refreshReusablePipelineCatalog = async () => {
    const pipelines = await fetchReusablePipelines();
    setReusablePipelines(pipelines);
    return pipelines;
  };

  const handleRefreshReusablePipelineCatalog = async () => {
    try {
      setIsLoadingReusablePipelines(true);
      await refreshReusablePipelineCatalog();
    } catch (error) {
      toast.error("Could not refresh reusable pipelines", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    } finally {
      setIsLoadingReusablePipelines(false);
    }
  };

  const attachSelectedReusablePipeline = async () => {
    const pipelineUid = selectedReusablePipeline;
    if (!selectedNode || !pipelineUid) return;
    try {
      setIsLoadingReusablePipelines(true);
      const preview = await previewReusablePipelineAttachment({
        flowId: selectedNode.id,
        pipelineUid,
      });
      if (preview.compatibility.conflicts.length === 0) {
        const attached = await attachReusablePipeline({
          flowId: selectedNode.id,
          pipelineUid,
            inputMapping: preview.compatibility.input_mapping,
          outputMapping: preview.compatibility.output_mapping,
        });
        applyReusablePipelineDefinition(attached, { persist: false });
        toast.success("Reusable pipeline attached", {
          description: attached.reference.pipeline_name,
        });
        return;
      }
      setPendingAttachment(preview);
      setAttachmentInputMapping(preview.compatibility.input_mapping);
      setAttachmentOutputMapping(preview.compatibility.output_mapping);
      setIsAttachmentReviewOpen(true);
    } catch (error) {
      toast.error("Could not attach reusable pipeline", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    } finally {
      setIsLoadingReusablePipelines(false);
    }
  };

  const confirmReusablePipelineAttachment = async () => {
    if (!selectedNode || !pendingAttachment) return;
    try {
      setIsAttachingReusablePipeline(true);
      const attached = await attachReusablePipeline({
        flowId: selectedNode.id,
        pipelineUid: pendingAttachment.reference.pipeline_uid,
        inputMapping: attachmentInputMapping,
        outputMapping: attachmentOutputMapping,
      });
      applyReusablePipelineDefinition(attached, { persist: false });
      setIsAttachmentReviewOpen(false);
      setPendingAttachment(null);
      toast.success("Subpipeline updated", {
        description: attached.reference.pipeline_name,
      });
    } catch (error) {
      toast.error("Could not update Subpipeline", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    } finally {
      setIsAttachingReusablePipeline(false);
    }
  };

  // Upload newly added files through the backend. Same filename replaces older entry.
  const handleFileUpload = async (
    e: React.ChangeEvent<HTMLInputElement>,
    role: NodeFileRole,
  ) => {
    if (!canManageFiles) return;
    if (!selectedNode) return;
    const picked = e.target.files ? Array.from(e.target.files) : [];
    if (picked.length === 0) return;
    if (role === "code") {
      try {
        const archive = new JSZip();
        for (const file of picked) archive.file(`Task/${file.name}`, file);
        const bundle = new File([await archive.generateAsync({type:'blob'})], 'task.zip', {type:'application/zip'});
        const report = await checkTaskPackages(bundle, {Task: selectedNode.id});
        if (!report.valid) throw new Error(report.errors.map(error => error.message).join('\n'));
        const result = await importTaskPackages(bundle, report);
        const attached = result.packages[0];
        if (latestSelectedNodeRef.current?.id === selectedNode.id) {
          setFiles(attached.files);
          pushNodeUpdate({files: attached.files, generated_artifact: attached.artifact});
        }
        toast.success('Package validated and imported', {description: 'The complete package replaced previous code. Run it to verify execution.'});
      } catch (error) {
        toast.error('Package was not replaced', {description: error instanceof Error ? error.message : 'Validation failed'});
      } finally { e.target.value = ''; }
      return;
    }
    const existing = files;
    // Map filename -> index in existing array
    const nameToIndex = new Map<string, number>();
    existing.forEach((f, idx) => {
      const fileName = getNodeFileName(f);
      if (fileName) nameToIndex.set(fileName, idx);
    });
    const uploadedFiles = [...existing];
    let latestGeneratedArtifact: GeneratedArtifact | undefined;
    let changedCount = 0;
    for (const f of picked) {
      try {
        const uploadResult = await uploadNodeFile(selectedNode.id, f, role);
        if (uploadResult?.generated_artifact) {
          latestGeneratedArtifact = uploadResult.generated_artifact as GeneratedArtifact;
        }
        const uploadedRef = uploadedFileReference(uploadResult, role);
        const idx = nameToIndex.get(f.name);
        if (idx != null) {
          uploadedFiles[idx] = uploadedRef;
        } else {
          uploadedFiles.push(uploadedRef);
          nameToIndex.set(f.name, uploadedFiles.length - 1);
        }
        changedCount += 1;
      } catch (err) {
        console.warn(`[PropertiesPanel.tsx] Upload failed for ${f.name} on node ${selectedNode.id}:`, err);
        toast.error(`Could not upload ${f.name}`, {
          description: err instanceof Error ? err.message : "The file was rejected.",
        });
      }
    }
    if (changedCount > 0 && latestSelectedNodeRef.current?.id === selectedNode.id) {
      setFiles(uploadedFiles);
      pushNodeUpdate({
        files: uploadedFiles,
        ...(latestGeneratedArtifact
          ? { generated_artifact: latestGeneratedArtifact }
          : {}),
      });
    }
    e.target.value = "";
  };

  const removeFile = async (index: number) => {
    if (!selectedNode) return;
    const fileToRemove = files[index];
    if (!fileToRemove) return;
    try {
      const removeResult = await removeNodeFile(selectedNode.id, fileToRemove);
      const updatedFiles = files.filter((_, i) => i !== index);
      setFiles(updatedFiles);
      pushNodeUpdate({
        files: updatedFiles,
        ...(removeResult?.generated_artifact
          ? { generated_artifact: removeResult.generated_artifact as GeneratedArtifact }
          : {}),
      });
    } catch (err) {
      console.warn("[PropertiesPanel.tsx] File removal failed; keeping frontend state unchanged:", err);
    }
  };

  const viewFile = async (file: NodeFileReference, index: number) => {
    if (!selectedNode) return;
    const fileName = getNodeFileName(file);
    setPreviewFileName(fileName);
    setPreviewFileIndex(index);
    setIsEditing(false);
    setCanEditPreview(false);
    setIsPreviewLoading(false);

    if (isBrowserFile(file)) {
      setPreviewFile(file);
      setCanEditPreview(isTextPreviewFile(file));
      if (file.type.startsWith('image/')) {
        setPreviewType('image');
        setPreviewContent(URL.createObjectURL(file));
        setEditedContent('');
      } else if (isTextPreviewFile(file)) {
        setPreviewType('text');
        try {
          const c = await file.text();
          setPreviewContent(c);
          setEditedContent(c);
        } catch {
          setPreviewContent('Error reading file content');
          setEditedContent('');
        }
      } else {
        setPreviewType('binary');
        setPreviewContent(`Preview is not available for ${fileName}.`);
        setEditedContent('');
      }
      return;
    }

    setPreviewFile(null);
    setIsPreviewLoading(true);
    setPreviewContent('');
    try {
      const response = await readNodeFile(selectedNode.id, file);
      if (isImagePreviewName(fileName)) {
        const blob = await response.blob();
        setPreviewType('image');
        setPreviewContent(URL.createObjectURL(blob));
        setEditedContent('');
      } else if (isTextPreviewName(fileName)) {
        const text = await response.text();
        setPreviewType('text');
        setPreviewContent(text);
        setEditedContent(text);
        setCanEditPreview(true);
      } else {
        setPreviewType('binary');
        setPreviewContent(`Preview is not available for ${fileName}.`);
        setEditedContent('');
      }
    } catch (err) {
      console.warn("[PropertiesPanel.tsx] Failed to load file preview:", err);
      setPreviewType('binary');
      setPreviewContent(`Preview is not available for ${fileName}.`);
      setEditedContent('');
    } finally {
      setIsPreviewLoading(false);
    }
  };

  // Save edited text file through the backend
  const saveFileChanges = async () => {
    if (!selectedNode) return;
    if (previewFileIndex === -1 || previewType !== 'text') return;

    const currentFile = files[previewFileIndex];
    if (!currentFile) return;
    const currentFileName = getNodeFileName(currentFile);
    const currentFileRole = getNodeFileRole(currentFile);
    if (!currentFileName) return;
    const fileType = previewFile?.type || "text/plain";
    const newFile = new File([new Blob([editedContent], { type: fileType })], currentFileName, {
      type: fileType,
      lastModified: Date.now(),
    });

    try {
      const updatedFiles = [...files];
      let updatedGeneratedArtifact: GeneratedArtifact | undefined;
      if (isBrowserFile(currentFile)) {
        const uploadResult = await uploadNodeFile(selectedNode.id, newFile, currentFileRole);
        if (uploadResult?.generated_artifact) {
          updatedGeneratedArtifact = uploadResult.generated_artifact as GeneratedArtifact;
        }
        updatedFiles[previewFileIndex] = uploadedFileReference(
          uploadResult,
          currentFileRole,
        );
        setPreviewFile(newFile);
      } else {
        const updateResult = await updateNodeTextFile(selectedNode.id, currentFile, editedContent);
        if (updateResult?.generated_artifact) {
          updatedGeneratedArtifact = updateResult.generated_artifact as GeneratedArtifact;
        }
        updatedFiles[previewFileIndex] = uploadedFileReference(updateResult, currentFileRole);
      }

      setFiles(updatedFiles);
      pushNodeUpdate({
        files: updatedFiles,
        ...(updatedGeneratedArtifact
          ? { generated_artifact: updatedGeneratedArtifact }
          : {}),
      });
      setPreviewContent(editedContent);
      setIsEditing(false);
    } catch (err) {
      console.warn("[PropertiesPanel.tsx] File update failed; keeping frontend state unchanged:", err);
    }
  };

  const handleGenerateScript = async () => {
    if (!selectedNode || !canGenerateScript || isGeneratingScript) return;
    if (onGenerateCode) {
      onGenerateCode(selectedNode.id);
      return;
    }
    setIsGeneratingScript(true);
    try {
      const result = await generateNodeScript(selectedNode.id, activeChatbotConfig);
      const generatedArtifact = result?.generated_artifact as GeneratedArtifact | undefined;
      const generatedFiles = Array.isArray(result?.files)
        ? normalizeFileReferences(result.files).map((file) => withNodeFileRole(file, "code"))
        : [];
      const mergedFiles = [...files];
      const indexByName = new Map<string, number>();
      mergedFiles.forEach((file, index) => {
        const fileName = getNodeFileName(file);
        if (fileName) indexByName.set(fileName, index);
      });
      generatedFiles.forEach((file) => {
        const fileName = getNodeFileName(file);
        if (!fileName) return;
        const existingIndex = indexByName.get(fileName);
        if (existingIndex == null) {
          indexByName.set(fileName, mergedFiles.length);
          mergedFiles.push(file);
        } else {
          mergedFiles[existingIndex] = file;
        }
      });
      setFiles(mergedFiles);
      pushNodeUpdate({
        files: mergedFiles,
        ...(generatedArtifact ? { generated_artifact: generatedArtifact } : {}),
      });
      const status = generatedArtifact?.validation_report?.status || "generated";
      toast("Script generated", {
        description: `Runtime bundle ${status}.`,
      });
    } catch (error) {
      toast("Script generation failed", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    } finally {
      setIsGeneratingScript(false);
    }
  };

  const setParamValue = (key: string, value: string) => {
    if (secretParamKeys.includes(key)) {
      setSecretDrafts((current) => ({ ...current, [key]: value }));
      return;
    }
    const next = { ...param, [key]: value };
    setParam(next);
    pushNodeUpdate({
      param: next,
      secret_params: secretParamKeys,
    });
  };

  const commitSecretValue = async (key: string) => {
    if (!selectedNode?.id) return;
    const value = secretDrafts[key] || "";
    if (!value) return;
    try {
      await storeNodeSecret(selectedNode.id, key, value);
      setConfiguredSecretParams((current) => new Set([...current, key]));
      setSecretDrafts((current) => ({ ...current, [key]: "" }));
      setRevealedSecretParams((current) => {
        const next = new Set(current);
        next.delete(key);
        return next;
      });
      toast.success(`${key} stored securely`);
    } catch (error) {
      toast.error(`Could not store ${key}`, {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    }
  };

  const setParameterSensitive = async (key: string, sensitive: boolean) => {
    const currentValue = String(param[key] ?? "");
    if (sensitive) {
      const nextSecrets = Array.from(new Set([...secretParamKeys, key]));
      const next = { ...param, [key]: "" };
      setParam(next);
      setSecretParamKeys(nextSecrets);
      if (currentValue) setSecretDrafts((current) => ({ ...current, [key]: currentValue }));
      pushNodeUpdate({ param: next, secret_params: nextSecrets });
      if (currentValue && selectedNode?.id) {
        try {
          await storeNodeSecret(selectedNode.id, key, currentValue);
          setConfiguredSecretParams((current) => new Set([...current, key]));
          setSecretDrafts((current) => ({ ...current, [key]: "" }));
        } catch (error) {
          toast.error(`Could not store ${key}`, {
            description: error instanceof Error ? error.message : "Unknown error",
          });
        }
      }
      return;
    }

    const restoredValue = secretDrafts[key] || "";
    const nextSecrets = secretParamKeys.filter((name) => name !== key);
    const next = { ...param, [key]: restoredValue };
    setParam(next);
    setSecretParamKeys(nextSecrets);
    setConfiguredSecretParams((current) => {
      const updated = new Set(current);
      updated.delete(key);
      return updated;
    });
    setSecretDrafts((current) => {
      const updated = { ...current };
      delete updated[key];
      return updated;
    });
    pushNodeUpdate({ param: next, secret_params: nextSecrets });
    if (selectedNode?.id) {
      void deleteNodeSecret(selectedNode.id, key).catch(reportSecretRemovalError);
    }
  };

  const addParameter = (suggestedName?: string, sensitive = false) => {
    const name = (suggestedName ?? newParameterName).trim();
    if (!name) return;
    if (!USER_PARAMETER_NAME_PATTERN.test(name)) {
      toast.error("Use a simple parameter name", {
        description: "Start with a letter or underscore; then use letters, numbers, dots, dashes, or underscores.",
      });
      return;
    }
    if (Object.prototype.hasOwnProperty.call(param, name) || secretParamKeys.includes(name)) {
      toast.error(`Parameter ${name} already exists.`);
      return;
    }
    const next = { ...param, [name]: "" };
    const nextSecrets = sensitive || isSensitiveParameterName(name)
      ? Array.from(new Set([...secretParamKeys, name]))
      : secretParamKeys;
    setParam(next);
    setSecretParamKeys(nextSecrets);
    if (suggestedName === undefined) setNewParameterName("");
    parameterToFocus.current = name;
    pushNodeUpdate({ param: next, secret_params: nextSecrets });
  };

  const removeParameter = (key: string) => {
    const wasSecret = secretParamKeys.includes(key);
    const next = { ...param };
    delete next[key];
    const nextSecrets = secretParamKeys.filter((name) => name !== key);
    setParam(next);
    setSecretParamKeys(nextSecrets);
    setRevealedSecretParams((current) => {
      const updated = new Set(current);
      updated.delete(key);
      return updated;
    });
    pushNodeUpdate({ param: next, secret_params: nextSecrets });
    if (wasSecret && selectedNode?.id) {
      void deleteNodeSecret(selectedNode.id, key).catch(reportSecretRemovalError);
    }
  };

  const toggleSecretVisibility = (key: string) => {
    setRevealedSecretParams((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const renderFileArea = (
    role: NodeFileRole,
    indexedFiles: Array<{ file: NodeFileReference; index: number }>,
    inputRef: React.RefObject<HTMLInputElement>,
  ) => {
    const attachmentLabel = role === "code"
      ? "Python Code"
      : "Input";
    return (
    <div className="rounded-lg border border-dashed border-border p-3">
      <input
        ref={inputRef}
        type="file"
        multiple
        onChange={(event) => { void handleFileUpload(event, role); }}
        className="hidden"
      />
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => inputRef.current?.click()}
        className="w-full"
      >
        <Upload className="mr-2 h-4 w-4" />
        {role === "code" ? "Upload Task package files" : `Upload ${attachmentLabel} Files`}
      </Button>

      {indexedFiles.length === 0 ? (
        <p className="mt-3 text-center text-xs text-muted-foreground">
          No {attachmentLabel.toLowerCase()} files attached.
        </p>
      ) : (
        <div className="mt-3 space-y-2">
          {indexedFiles.map(({ file, index }) => (
            <div key={`${getNodeFileName(file)}-${index}`} className="flex items-center justify-between rounded bg-muted/50 p-2">
              <span className="min-w-0 flex-1 truncate text-xs">{getNodeFileName(file)}</span>
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => { void viewFile(file, index); }}
                  aria-label={`Preview ${getNodeFileName(file)}`}
                >
                  <Eye className="h-3 w-3" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => { void removeFile(index); }}
                  aria-label={`Remove ${getNodeFileName(file)}`}
                >
                  <X className="h-3 w-3" />
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
    );
  };

  const validationReport = selectedNode?.data.generated_artifact?.validation_report;
  const runtimeEnvironment = Array.isArray(
    selectedNode?.data.generated_artifact?.runtime_environment,
  )
    ? selectedNode.data.generated_artifact.runtime_environment.filter((item) => (
        item && typeof item === "object" && String(item.name || "").trim()
      )).map((item) => ({ ...item, name: String(item.name).trim() }))
    : [];
  const designValidationIssues = selectedNode?.data.validation_issues || [];
  const visibleDesignValidationIssues = designValidationIssues.filter((issue) => (
    issue.category !== "ports" && issue.category !== "implementation"
  ));
  const categoryStatus = (category: ValidationIssue['category']) => {
    const categoryIssues = designValidationIssues.filter((issue) => issue.category === category);
    if (categoryIssues.some((issue) => issue.severity === 'error')) return 'invalid';
    if (categoryIssues.length > 0) return 'warning';
    return 'valid';
  };
  const sectionStatus = (category: ValidationIssue['category']): "error" | "warning" | undefined => {
    const status = categoryStatus(category);
    return status === "invalid" ? "error" : status === "warning" ? "warning" : undefined;
  };
  const implementationMigrationError = taskImplementationMigrationError(selectedNode?.data.implementation);
  const implementationStatus = taskImplementationStatus({
    implementation: selectedNode?.data.implementation,
    artifact: selectedNode?.data.generated_artifact,
    hasPythonPackage: indexedCodeFiles.some(({ file }) => /(^|\/)main\.py$/i.test(getNodeFileName(file))),
    isGenerating: isGeneratingScript,
    hasImplementationErrors: designValidationIssues.some((issue) => (
      issue.category === "implementation" && issue.severity === "error"
    )),
  });
  const implementationStatusLabel = selectedNode?.data.generated_artifact?.status === "package_validated" ? "Package validated" : {
    missing: "Not added",
    generating: "Generating",
    current: "Current",
    stale: "Stale",
    invalid: "Invalid",
  }[implementationStatus];
  const packageEntry = indexedCodeFiles.find(({ file }) => /(^|\/)main\.py$/i.test(getNodeFileName(file)))
    || indexedCodeFiles[0];
  const hasValidationMessages = visibleDesignValidationIssues.length > 0
    || Boolean(validationReport?.errors?.length)
    || Boolean(validationReport?.warnings?.length);
  const focusIssueSection = (issue: ValidationIssue) => {
    const section = ["unknown-edge-port", "missing-edge-port"].includes(issue.code)
      ? "validation"
      : issue.category;
    window.setTimeout(() => {
      document.getElementById(`inspector-${section}`)?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  };
  const renderParametersSection = ({
    title = "Runtime parameters",
    description = "Values you configure manually for the attached code. The pipeline assistant never fills this section.",
  }: {
    title?: string;
    description?: string;
  } = {}) => (
    <InspectorSection
      id="inspector-configuration"
      title={title}
      description={description}
    >
      <div className="space-y-3">
      {editableParamEntries.map(([key, value]) => {
        const isSecret = secretParamKeys.includes(key);
        const isRevealed = revealedSecretParams.has(key);
        return (
          <div key={key} className="space-y-1.5 rounded-md border bg-background/50 p-2">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor={`parameter-${key}`} className="min-w-0 truncate font-mono text-xs">
                {key}
              </Label>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="h-7 w-7 shrink-0"
                onClick={() => removeParameter(key)}
                aria-label={`Remove parameter ${key}`}
              >
                <X className="h-3.5 w-3.5" />
              </Button>
            </div>
            <div className="flex items-center justify-between gap-3">
              <label htmlFor={`parameter-sensitive-${key}`} className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <Checkbox
                  id={`parameter-sensitive-${key}`}
                  checked={isSecret}
                  onCheckedChange={(checked) => {
                    void setParameterSensitive(key, checked === true);
                  }}
                  aria-label={`Mark ${key} as sensitive`}
                />
                Sensitive
              </label>
              {isSecret && configuredSecretParams.has(key) && (
                <Badge variant="outline" className="text-[10px]">Stored securely</Badge>
              )}
            </div>
            <div className="relative">
              <Input
                ref={(input) => {
                  if (input && parameterToFocus.current === key) {
                    input.focus();
                    parameterToFocus.current = null;
                  }
                }}
                id={`parameter-${key}`}
                type={isSecret && !isRevealed ? "password" : "text"}
                value={isSecret
                  ? (secretDrafts[key] || "")
                  : (typeof value === "string" ? value : JSON.stringify(value ?? ""))}
                onChange={(event) => setParamValue(key, event.target.value)}
                onBlur={() => { if (isSecret) void commitSecretValue(key); }}
                placeholder={isSecret
                  ? (configuredSecretParams.has(key) ? "Stored securely — enter to replace" : "Enter sensitive value")
                  : "Value"}
                className={isSecret ? "pr-9" : undefined}
              />
              {isSecret && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="absolute right-0 top-0 h-9 w-9"
                  onClick={() => toggleSecretVisibility(key)}
                  aria-label={isRevealed ? `Hide ${key}` : `Show ${key}`}
                >
                  {isRevealed ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </Button>
              )}
            </div>
          </div>
        );
      })}
        {editableParamEntries.length === 0 && (
          <p className="text-xs text-muted-foreground">No parameters added.</p>
        )}
        <div className="flex gap-2">
          <Input
            aria-label="New parameter name"
            value={newParameterName}
            onChange={(event) => setNewParameterName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                addParameter();
              }
            }}
            placeholder="Parameter name"
          />
          <Button
            type="button"
            variant="outline"
            onClick={() => addParameter()}
            disabled={!newParameterName.trim()}
          >
            <Plus className="mr-1.5 h-4 w-4" />
            Add
          </Button>
        </div>
      </div>
    </InspectorSection>
  );

  const sourceFilesAs = filesAs(param);
  const changeSourceFilesAs = (mode: FilesAs) => {
    if (mode === sourceFilesAs) return;
    const next = { ...param };
    if (mode === FILES_AS_SEPARATE) next[FILES_AS_PARAMETER] = FILES_AS_SEPARATE;
    else delete next[FILES_AS_PARAMETER];
    const nextPorts = mode === FILES_AS_SEPARATE
      ? separateSourcePorts(files)
      : normalizeNodePorts(undefined, "source");
    setParam(next);
    setPorts(nextPorts);
    pushNodeUpdate({ param: next, ports: nextPorts });
    if ((connectedPorts.outputs || []).length > 0) {
      toast.warning("Reconnect this Source", {
        description: "Its outputs changed. Connections from outputs that no longer exist are flagged until you reconnect them.",
      });
    }
  };

  const renderInputFilesSection = () => (
    <InspectorSection
      title="Input Files"
      description="Upload the files this Source provides to the pipeline. These files are used when the pipeline runs."
    >
      {renderFileArea("data", indexedDataFiles, dataFileInputRef)}
      {(indexedDataFiles.length > 1 || sourceFilesAs === FILES_AS_SEPARATE) && (
        <div className="space-y-2" role="radiogroup" aria-label="How this Source publishes its files">
          <Label className="text-xs">Publish the files as</Label>
          <div className="grid grid-cols-2 gap-2">
            {([
              [FILES_AS_COLLECTION, "One collection", "Files of the same kind (e.g. daily CSVs). One output; a Parallel Map can process each file."],
              [FILES_AS_SEPARATE, "One output per file", "Files with different roles (e.g. patients + visits). Each file gets its own output and branch."],
            ] as const).map(([mode, title, hint]) => (
              <button
                key={mode}
                type="button"
                role="radio"
                aria-checked={sourceFilesAs === mode}
                onClick={() => changeSourceFilesAs(mode)}
                className={cn(
                  "rounded-md border p-2 text-left text-xs transition-colors",
                  sourceFilesAs === mode ? "border-primary bg-primary/10" : "border-border hover:bg-muted/50",
                )}
              >
                <div className="font-medium">{title}</div>
                <div className="mt-0.5 text-muted-foreground">{hint}</div>
              </button>
            ))}
          </div>
        </div>
      )}
    </InspectorSection>
  );

  return (
    <div data-tour="inspector" className={cn("w-full border-l border-border bg-card text-card-foreground flex flex-col h-full", className)}>
      <div className="p-4 border-b border-border">
        <div className="flex items-center justify-between">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold">Properties</h2>
            {selectedNode && <>
              <p className="mt-1 wrap-break-word text-sm font-medium">{label.trim() || `Untitled ${getStepTypeLabel(nodeType)}`}</p>
              <p className="break-all text-xs text-muted-foreground">ID: {selectedNode.id}</p>
            </>}
            <p className="text-xs text-muted-foreground mt-1">
              {selectedNode ? `${getStepTypeLabel(nodeType)} details` : "Select a node to edit"}
            </p>
          </div>
        </div>
      </div>

      {selectedNode ? (
        <div className="p-4 flex-1 overflow-y-auto">
          <div className="space-y-4">
            {hasValidationMessages && <InspectorSection
              id="inspector-validation"
              title="Validation"
              description="Review anything that still needs attention before running the pipeline."
              status={visibleDesignValidationIssues.some((issue) => issue.severity === "error")
                ? "error"
                : visibleDesignValidationIssues.length > 0
                  ? "warning"
                  : undefined}
            >
              {visibleDesignValidationIssues.length === 0 ? (
                <p className="text-xs text-[hsl(var(--success-foreground))]">No design-time issues on this component.</p>
              ) : (
                <div className="space-y-1.5">
                  {visibleDesignValidationIssues.map((issue, index) => (
                    <button
                      key={`${issue.code}-${index}`}
                      type="button"
                      onClick={() => focusIssueSection(issue)}
                      className={cn(
                        "w-full rounded border p-2 text-left text-xs transition-colors hover:bg-muted/60",
                        issue.severity === "error"
                          ? "border-destructive/30 text-destructive"
                          : "border-amber-500/30 text-amber-500",
                      )}
                    >
                      <span className="font-medium capitalize">{issue.category}:</span> {issue.message}
                    </button>
                  ))}
                </div>
              )}
              {Array.isArray(validationReport?.errors) && validationReport.errors.length > 0 && (
                <div className="rounded border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">
                  {validationReport.errors.join(" ")}
                </div>
              )}
              {Array.isArray(validationReport?.warnings) && validationReport.warnings.length > 0 && (
                <div className="rounded border border-amber-500/30 bg-amber-500/10 p-2 text-xs text-amber-500">
                  {validationReport.warnings.join(" ")}
                </div>
              )}
            </InspectorSection>}

            <InspectorSection
              id="inspector-graph"
              title="Details"
              description="Describe what this component should do."
              status={sectionStatus("graph")}
            >
              <div className="space-y-2">
                <Label htmlFor="node-label" className="text-sm">Name</Label>
                <Input
                  id="node-label"
                  value={label}
                  onChange={handleLabelChange}
                  placeholder="Enter component label"
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="node-description" className="text-sm">Description</Label>
                <Textarea
                  id="node-description"
                  value={description}
                  onChange={handleDescriptionChange}
                  placeholder={nodeType === "source"
                    ? "Describe the incoming data and any important assumptions"
                    : "Describe this pipeline component"}
                  className="min-h-20 resize-y"
                />
              </div>
            </InspectorSection>

            {canManageInputFiles && renderInputFilesSection()}

            {showPluginSection && (
              <InspectorSection
                id="inspector-plugin"
                title="Plugin"
                description="This step calls a third-party tool's deployed REST API."
                status={activePluginId && !activePlugin ? "error" : undefined}
              >
                <PluginStepSettings
                  manifest={activePlugin?.manifest}
                  missingPluginId={pluginRegistry.loaded && !pluginRegistry.error ? activePluginId : null}
                  param={param}
                  secretParamKeys={secretParamKeys}
                  secretDrafts={secretDrafts}
                  configuredSecrets={configuredSecretParams}
                  revealedSecrets={revealedSecretParams}
                  onParameterChange={setParamValue}
                  onSecretCommit={(name) => { void commitSecretValue(name); }}
                  onToggleSecret={toggleSecretVisibility}
                  onAddSecret={(name) => addParameter(name, true)}
                />
              </InspectorSection>
            )}

            {["source", "destination"].includes(nodeType) && !activePluginId && (
              <InspectorSection
                id="inspector-connection"
                title="Connection"
                description="No setup is needed for most pipelines."
                status={sectionStatus("configuration")}
              >
                <details className="rounded-md border border-border bg-muted/10">
                  <summary className="cursor-pointer px-3 py-2 text-xs font-medium">
                    Advanced settings
                  </summary>
                  <div className="space-y-3 border-t border-border p-3">
                    <div className="space-y-2">
                      <Label htmlFor="connector-type">Connector type</Label>
                      <select
                        id="connector-type"
                        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                        value={currentTemplate}
                        onChange={(event) => handleTemplateChange(event.target.value)}
                      >
                        {connectorTemplateGroups.map((group) => (
                          <optgroup key={group.category} label={group.category}>
                            {group.options.map((option) => (
                              <option key={option.value} value={option.value}>{option.label}</option>
                            ))}
                          </optgroup>
                        ))}
                      </select>
                    </div>
                    {renderParametersSection({
                      title: "Connection settings",
                      description: "Only change these settings if this step needs a specific external connection. Sign-in details are kept private.",
                    })}
                  </div>
                </details>
              </InspectorSection>
            )}

            {nodeType === "flow" && (
              <InspectorSection
                id="inspector-flow"
                title="Flow behavior"
                description="Flow components control scheduling and routing; they do not transform the value themselves."
                status={sectionStatus("configuration")}
              >
                {showTemplateSelector && (
                  <div className="space-y-2">
                    <Label htmlFor="flow-behavior">Behavior</Label>
                    <select
                      id="flow-behavior"
                      className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                      value={currentTemplate}
                      onChange={(event) => handleTemplateChange(event.target.value)}
                    >
                      {templateGroups.map((group) => (
                        <optgroup key={group.category} label={group.category}>
                          {group.options.map((option) => (
                            <option key={option.value} value={option.value}>{option.label}</option>
                          ))}
                        </optgroup>
                      ))}
                    </select>
                  </div>
                )}
                {currentTemplate === "Condition" && (
                  <div className="space-y-3">
                    <div className="flex gap-2 rounded-md border border-purple-500/25 bg-purple-500/10 p-3 text-xs text-muted-foreground">
                      <GitBranch className="mt-0.5 h-4 w-4 shrink-0 text-purple-400" />
                      <p>The incoming value is forwarded through exactly one branch. Connect <strong className="text-foreground">when_true</strong>; connect <strong className="text-foreground">when_false</strong> when the rejected path needs handling.</p>
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="flow-condition-expression">Expression</Label>
                      <Textarea
                        id="flow-condition-expression"
                        value={String(param.expression ?? "")}
                        onChange={(event) => setFlowParameter("expression", event.target.value)}
                        placeholder={'value.status == "valid"'}
                        className="min-h-20 font-mono text-xs"
                      />
                      <p className="text-[11px] text-muted-foreground">
                        Use <code className="rounded bg-muted px-1 py-0.5">value</code> for the incoming value, for example <code className="rounded bg-muted px-1 py-0.5">value.score &gt;= 0.8</code>.
                      </p>
                    </div>
                  </div>
                )}

                {currentTemplate === "Parallel Map" && (
                  <div className="space-y-3">
                    <div className="rounded-md border border-purple-500/25 bg-purple-500/10 p-3 text-xs text-muted-foreground">
                      The <strong className="text-foreground">items</strong> input is a collection (a folder of files or a Collect result). Every step between <strong className="text-foreground">item</strong> and the next <strong className="text-foreground">Collect</strong> runs once per item; write those steps for a single item.
                    </div>
                    <div className="grid grid-cols-2 gap-3">
                      <div className="space-y-2">
                        <Label htmlFor="flow-max-concurrency">Maximum concurrency</Label>
                        <Input
                          id="flow-max-concurrency"
                          type="number"
                          min={1}
                          step={1}
                          value={String(param.max_concurrency ?? "")}
                          onChange={(event) => setFlowParameter(
                            "max_concurrency",
                            event.target.value === "" ? "" : Number(event.target.value),
                          )}
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="flow-failure-policy">If one item fails</Label>
                        <select
                          id="flow-failure-policy"
                          className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                          value={String(param.failure_policy || "stop")}
                          onChange={(event) => setFlowParameter("failure_policy", event.target.value)}
                        >
                          <option value="stop">Stop remaining items</option>
                          <option value="continue">Continue other items</option>
                        </select>
                      </div>
                    </div>
                  </div>
                )}

                {currentTemplate === "Collect" && (
                  <div className="rounded-md border border-purple-500/25 bg-purple-500/10 p-3 text-xs text-muted-foreground">
                    Closes the Parallel Map before it. The <strong className="text-foreground">items</strong> output is one folder with a subfolder per item and an <code className="rounded bg-muted px-1 py-0.5">_items.json</code> index; failed items are listed there and left out.
                  </div>
                )}

                {currentTemplate === "Flow" && (
                  <div className="rounded-md border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
                    This compatibility template has no behavior. Select Condition, Parallel Map, or Collect above.
                  </div>
                )}
              </InspectorSection>
            )}

            {showTaskImplementation && renderParametersSection()}

            {showTaskImplementation && runtimeEnvironment.length > 0 && (
              <InspectorSection
                id="inspector-runtime-environment"
                title="Environment variables detected"
                description="Click a variable to add it to Runtime parameters, then enter its value."
                status={runtimeEnvironment.some((item) => item.required) ? "warning" : undefined}
              >
                <div className="space-y-2">
                  {runtimeEnvironment.map((item) => (
                    <button
                      type="button"
                      onClick={() => addParameter(item.name, item.secret)}
                      disabled={Object.prototype.hasOwnProperty.call(param, item.name) || secretParamKeys.includes(item.name)}
                      aria-label={`Add ${item.name} to Runtime parameters`}
                      key={String(item.name)}
                      className="flex w-full flex-col items-start gap-2 rounded-md border border-amber-500/25 bg-amber-500/5 p-2 text-left transition-colors hover:bg-amber-500/10 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default disabled:opacity-60"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-mono text-xs font-medium">{item.name}</p>
                        <p className="mt-1 text-[11px] text-muted-foreground">
                          {item.description || "Referenced by main.py at runtime."}
                        </p>
                      </div>
                      <div className="flex shrink-0 gap-1">
                        <Badge variant="outline" className="text-[10px]">
                          {Object.prototype.hasOwnProperty.call(param, item.name) || secretParamKeys.includes(item.name) ? "Added" : "+ Add"}
                        </Badge>
                        <Badge variant="outline" className="text-[10px]">
                          {item.required ? "Required" : "Optional"}
                        </Badge>
                        {item.secret && (
                          <Badge variant="outline" className="text-[10px]">Sensitive</Badge>
                        )}
                      </div>
                    </button>
                  ))}
                </div>
              </InspectorSection>
            )}

            {showTaskImplementation && (
              <InspectorSection
                id="inspector-implementation"
                title="Implementation"
                description="Generate a Task package or upload main.py and inlumen.task.json with optional dependencies and helper files."
                status={implementationStatus === "invalid" ? "error" : sectionStatus("implementation")}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Badge variant="outline">{implementationStatusLabel}</Badge>
                  <div className="flex items-center gap-2">
                    {packageEntry && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => { void viewFile(packageEntry.file, packageEntry.index); }}
                      >
                        View code
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      onClick={() => { void handleGenerateScript(); }}
                      disabled={isGeneratingScript}
                    >
                      {isGeneratingScript
                        ? <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                        : <Wand2 className="mr-2 h-4 w-4" />}
                      Generate with AI
                    </Button>
                  </div>
                </div>
                {implementationMigrationError && (
                  <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-xs text-destructive">
                    {implementationMigrationError} The original metadata has been preserved.
                  </p>
                )}
                {renderFileArea("code", indexedCodeFiles, codeFileInputRef)}
                <TaskPackageHelp />
              </InspectorSection>
            )}

            {nodeType === "task" && !activePluginId && (
              <InspectorSection
                id="inspector-outputs"
                title="Outputs"
                description="A Task can publish several results, one per output. Connected steps receive only the file of the output they are connected to."
              >
                <TaskOutputsEditor
                  outputs={ports.outputs}
                  artifacts={declaredOutputArtifacts(param)}
                  connectedPorts={connectedPorts.outputs || []}
                  onChange={(outputs, artifacts) => {
                    const nextPorts = { ...ports, outputs };
                    // Stored with the node's parameters (implementation is
                    // derived server-side); never passed to the step at run time.
                    const next = { ...param };
                    if (artifacts.length) next[OUTPUT_ARTIFACTS_PARAMETER] = artifacts;
                    else delete next[OUTPUT_ARTIFACTS_PARAMETER];
                    setPorts(nextPorts);
                    setParam(next);
                    pushNodeUpdate({ ports: nextPorts, param: next });
                  }}
                />
              </InspectorSection>
            )}

            {nodeType === "subpipeline" && (
              <>
                <InspectorSection
                  title="Referenced Pipeline"
                  description="This component invokes a saved reusable pipeline. Its definition cannot be edited."
                >
                  <div className="rounded-md border border-cyan-400/20 bg-cyan-500/5 p-3 text-xs">
                    <div className="font-medium text-cyan-600 dark:text-cyan-300">
                      {selectedNode.data.subpipeline?.reference?.pipeline_name || 'No reusable pipeline attached'}
                    </div>
                    <div className="mt-1 text-muted-foreground">
                      {ports.inputs.length} input{ports.inputs.length === 1 ? '' : 's'} · {ports.outputs.length} output{ports.outputs.length === 1 ? '' : 's'}
                    </div>
                    {selectedNode.data.subpipeline?.resolution_error && (
                      <div className="mt-2 text-red-500">{selectedNode.data.subpipeline.resolution_error}</div>
                    )}
                  </div>
                  <Button type="button" variant="outline" size="sm"
                    disabled={!selectedSubpipelinePipelineUid}
                    onClick={() => setIsReusableViewerOpen(true)}>View pipeline</Button>
                  <div className="space-y-2">
                    <Label htmlFor="reusable-pipeline-selection">Reusable pipeline</Label>
                    <select
                      id="reusable-pipeline-selection"
                      className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                      value={selectedReusablePipeline}
                      disabled={isLoadingReusablePipelines}
                      onChange={(event) => setSelectedReusablePipeline(event.target.value)}
                    >
                      <option value="">Select a reusable pipeline…</option>
                      {reusablePipelines.map((pipeline) => (
                        <option key={pipeline.uid} value={pipeline.uid} disabled={Boolean(pipeline.unavailable_reason)}>
                          {pipeline.name}{pipeline.unavailable_reason ? " · Unavailable (nested subpipeline)" : ""}
                        </option>
                      ))}
                    </select>
                    <Button
                      type="button"
                      size="sm"
                      disabled={!selectedReusablePipeline || isLoadingReusablePipelines}
                      onClick={() => { void attachSelectedReusablePipeline(); }}
                    >
                      {isLoadingReusablePipelines ? "Attaching…" : "Use selected pipeline"}
                    </Button>
                  </div>
                  <div className="rounded-md border border-dashed p-3 text-xs text-muted-foreground">
                    Create reusable pipelines from <strong className="text-foreground">Lab → Reusable pipelines → Manage</strong> using the main canvas. Reusable pipelines cannot contain another Subpipeline.
                  </div>
                  {selectedNode.data.subpipeline?.graph && !selectedNode.data.subpipeline?.reference && (
                    <p role="alert" className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-700 dark:text-amber-300">
                      This component contains a legacy embedded pipeline. Rebuild it on the main canvas, save it for reuse, then select the saved pipeline here. The embedded metadata remains preserved.
                    </p>
                  )}
                  <div className="flex justify-end">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => { void handleRefreshReusablePipelineCatalog(); }}
                    >
                      Refresh library
                    </Button>
                  </div>
                </InspectorSection>
              </>
            )}

            <NodeRunOutputs nodeId={selectedNode.id} />
          </div>
        </div>
      ) : (
        <div className="flex-1 flex items-center justify-center p-6 text-center">
          <div>
            <p className="text-muted-foreground">No node selected</p>
            <p className="text-xs text-muted-foreground mt-2">
              Click on a node in the canvas to edit its properties
            </p>
          </div>
        </div>
      )}

      <ReusablePipelineViewerDialog
        reference={isReusableViewerOpen ? selectedNode?.data.subpipeline?.reference || null : null}
        onClose={() => setIsReusableViewerOpen(false)}
      />
      <AlertDialog open={isAttachmentReviewOpen} onOpenChange={setIsAttachmentReviewOpen}>
        <AlertDialogContent className="max-w-2xl">
          <AlertDialogHeader>
            <AlertDialogTitle>Review Subpipeline change</AlertDialogTitle>
            <AlertDialogDescription>
              This component’s reference and every affected connection will be updated together.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {pendingAttachment && (
            <div className="max-h-[55vh] space-y-4 overflow-y-auto text-sm">
              <div className="rounded-md border p-3">
                <div className="font-medium">
                  {pendingAttachment.reference.pipeline_name}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">
                  Available connections: {pendingAttachment.interface.inputs.length} input{pendingAttachment.interface.inputs.length === 1 ? "" : "s"}
                  {" · "}{pendingAttachment.interface.outputs.length} output{pendingAttachment.interface.outputs.length === 1 ? "" : "s"}
                </div>
              </div>
              {pendingAttachment.compatibility.conflicts.length === 0 ? (
                <div className="rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3 text-emerald-700 dark:text-emerald-300">
                  Connected ports have an unambiguous compatible mapping. No connections will be lost.
                </div>
              ) : (
                <div className="space-y-3">
                  <p className="text-xs text-amber-600 dark:text-amber-300">
                    Choose where each existing connection should move. Only type-compatible ports are available.
                  </p>
                  {pendingAttachment.compatibility.conflicts.map((conflict) => {
                    const mapping = conflict.direction === "inputs" ? attachmentInputMapping : attachmentOutputMapping;
                    const setMapping = conflict.direction === "inputs" ? setAttachmentInputMapping : setAttachmentOutputMapping;
                    return (
                      <div key={`${conflict.direction}-${conflict.port}`} className="space-y-1.5 rounded-md border p-3">
                        <Label htmlFor={`mapping-${conflict.direction}-${conflict.port}`}>
                          Existing {conflict.direction === "inputs" ? "input" : "output"} “{conflict.port}”
                        </Label>
                        <select
                          id={`mapping-${conflict.direction}-${conflict.port}`}
                          value={mapping[conflict.port] || ""}
                          onChange={(event) => setMapping((current) => ({ ...current, [conflict.port]: event.target.value }))}
                          className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                        >
                          <option value="">Select a compatible target…</option>
                          {conflict.candidates.map((candidate) => {
                            const id = typeof candidate === "string" ? candidate : candidate.id;
                            const text = typeof candidate === "string"
                              ? candidate
                              : `${candidate.name || candidate.id} · ${candidate.type}`;
                            return <option key={id} value={id}>{text}</option>;
                          })}
                        </select>
                        <p className="text-xs text-muted-foreground">{conflict.reason}</p>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={isAttachingReusablePipeline}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              disabled={
                isAttachingReusablePipeline
                || !pendingAttachment
                || pendingAttachment.compatibility.conflicts.some((conflict) => {
                  const mapping = conflict.direction === "inputs" ? attachmentInputMapping : attachmentOutputMapping;
                  return !mapping[conflict.port];
                })
              }
              onClick={(event) => {
                event.preventDefault();
                void confirmReusablePipelineAttachment();
              }}
            >
              {isAttachingReusablePipeline ? "Updating pipeline…" : "Use this pipeline"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <FilePreviewDialog
        open={Boolean(previewFileName)}
        fileName={previewFileName}
        previewContent={previewContent}
        previewType={previewType}
        isLoading={isPreviewLoading}
        canEdit={canEditPreview || previewType === 'text'}
        isEditing={isEditing}
        editedContent={editedContent}
        onClose={() => {
          setPreviewFile(null);
          setPreviewFileName('');
          setCanEditPreview(false);
          setIsPreviewLoading(false);
        }}
        onStartEditing={() => setIsEditing(true)}
        onCancelEditing={() => {
          setIsEditing(false);
          setEditedContent(previewContent);
        }}
        onEditedContentChange={setEditedContent}
        onSaveChanges={saveFileChanges}
      />
    </div>
  );
}
