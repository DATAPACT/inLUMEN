/**
 * The pipeline editor canvas: renders the graph with ReactFlow and keeps it in
 * step with the backend (load, polling, per-edit writes, undo and redo).
 * It also owns the code generation, version save, validation and import dialogs.
 * Pure helpers live in features/flow; add new logic there rather than here.
 */
import { GraphSaveStatus } from '@/components/flow/GraphSaveStatus';
import { TaskPackageHelp } from '@/components/properties/TaskPackageHelp';
import { checkTaskPackages, taskPackageFolder, taskDisplayName, taskConnections, copyExternalPrompt, pipelinePackageIssues, PackageImportError, importTaskPackages as commitTaskPackages, type PackageReport } from '@/features/flow/taskPackages';
import { clearPersistenceError, reportPersistenceError, getPersistenceState, graphReadTicket, graphRecoveryTicket, hasWriteInFlight, acknowledgeGraphRead, persistenceEpoch } from '@/features/flow/persistenceState';
import { readStoredArray, releaseDraftProtection } from '@/lib/workspaceStorage';
import { getWorkspaceStorage } from '@/lib/workspaceStorage';
import { startPolling } from '@/lib/polling';
import { findFreeNodePosition } from '@/features/flow/freePosition';
import { isPracticeCanvasActive, setPracticeCanvasActive } from '@/features/flow/practiceCanvas';
import React, { useState, useCallback, useRef, useEffect, forwardRef, useImperativeHandle, useMemo } from 'react';
import { ChatbotConfig, buildLLMRequestConfig } from '@/features/chat/chatbotService';
import ReactFlow, {
  Node,
  Edge,
  Controls,
  MiniMap,
  ReactFlowInstance,
  ReactFlowProvider,
  NodeChange,
  EdgeChange,
  Connection,
  ConnectionLineType,
  MarkerType,
  addEdge,
  applyNodeChanges,
  applyEdgeChanges,
  useNodesInitialized,
} from 'reactflow';

import { nodeTypes } from './NodeTypes';
import { PortDisplayContext } from '@/features/nodes/PortDisplayContext';
import { toast } from 'sonner';
import { cn } from "@/lib/utils";
import { FlowCanvasActionsPanel } from '@/components/flow/FlowCanvasActionsPanel';
import { CanvasContextMenu } from '@/components/flow/CanvasContextMenu';
import { useCanvasContextMenu } from '@/components/flow/useCanvasContextMenu';
import {
  addEdgeToBackend,
  addNodeToBackend,
  cancelPipelineScriptGenerationRun,
  clearPipelineScriptGenerationRuns,
  deleteEdgeFromBackend,
  deleteNodeFromBackend,
  fetchPipelineScriptGenerationRun,
  listPipelineScriptGenerationRuns,
  preparePipelineScriptGeneration,
  fetchPipelineVersions,
  fetchPipelineGraph,
  fetchPipelineUpdatedAt,
  restoreBackendGraphHistory,
  resumePipelineScriptGenerationRun,
  startPipelineScriptGenerationRun,
  type PipelineVersionGraph,
  type PipelineVersionSummary,
  type PipelineGenerationJob,
  type PipelineGenerationPreflight,
  type PipelineScriptGenerationMode,
  type PipelineScriptGenerationScope,
  MAIN_PIPELINE_VERSION_UID,
  rebuildBackendFromFlow,
  savePipelineVersion,
  updateNodePositionInBackend,
} from '@/features/flow/flowPersistence';
import {
  createAgentGraphSnapshot,
  downloadJsonFile,
  getNextNumericNodeId,
  normalizeGraph,
  compactGraphAfterNodeRemoval,
  type AgentGraphSnapshot,
  type NormalizedGraph,
} from '@/features/flow/flowGraph';
import { createProjectDocument, projectDocumentToGraph } from '@/features/flow/projectIr';
import { artifactKindLabel, designFromArtifact, isArtifactFile, isArtifactJson, needsModelConsent, secretsToEnterMessage, withSecretsToEnter, type ArtifactDesign, type CodeZipConsentRequest } from '@/features/flow/designFromArtifact';
import { CodeImportConsentDialog, ImportSummaryDialog } from './ArtifactImportDialogs';
import { attachBundleFiles, attachSourceFiles } from '@/features/flow/bundleAttachments';
import { findMissingFiles, missingFilesMessage, withoutMissingFiles } from '@/features/flow/importFileCheck';
import {
  effectiveGenerationStatus,
  GENERATION_TERMINAL_STATUSES,
  generationRunId,
  isRestorableGenerationRun,
} from '@/features/flow/generationState';
import {
  formatGenerationDuration,
  generationElapsedMs,
  generationCurrentStage,
  generationLiveProgress,
  generationProgressPercent,
} from '@/features/flow/generationProgress';
import {
  getValidationIssueSubject,
  validateGraph,
  type ValidationIssue,
} from '@/features/flow/flowValidation';
import { normalizeNodePorts, normalizeType } from '@/features/nodes/nodeSchema';
import { remapSubpipelineParentEdges } from '@/features/flow/subpipeline';
import { checkConnection, effectivePortType, inferOutputTypes } from '@/features/flow/portTypes';
import {
  ASSISTANT_GRAPH_FIT_DURATION,
  GRAPH_FIT_VIEW_OPTIONS,
  GRAPH_MIN_ZOOM,
  RESIZE_GRAPH_FIT_DURATION,
  useGraphViewportFit,
} from '@/features/flow/viewportFit';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Progress } from '@/components/ui/progress';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Textarea } from '@/components/ui/textarea';
import {
  AlertCircle,
  Activity,
  CheckCircle2,
  Clock3,
  Database,
  Loader2,
  Zap,
} from 'lucide-react';
import { hasUploadedSampleData, getSnapshotFileRef } from '@/features/flow/canvasNodeFiles';
import { modeToGenerationOptions, generationFailureMessage, failedGenerationStep, generationStageLabel, generationStatusLabel, formatGenerationCost, formatGenerationTokens } from '@/features/flow/generationDisplay';
import { graphLayoutSignature, GRAPH_HISTORY_LIMIT, GRAPH_HISTORY_COALESCE_MS, type GraphHistorySnapshot, normalizeViewport, cleanHistoryNodes, cleanHistoryEdges, graphHistorySignature, graphHistoryFingerprint, buildGraphHistorySnapshot } from '@/features/flow/graphHistory';

// Start existing workspaces in Details too: the old key persisted Compact
// automatically. Explicit choices made after this change remain remembered.
const PORT_DETAILS_STORAGE_KEY = 'inlumen-show-port-details-v2';

interface FlowCanvasProps {
  onNodeSelect: (node: Node | null, options?: { openInspector?: boolean }) => void;
  onNodesChange?: (nodes: Node[]) => void;
  onRemoveEdge?: (edgeId: string) => void;
  isLightMode?: boolean;
  activeChatbotConfig?: ChatbotConfig;
  pipelinePrompt?: string;
  onVersionSaved?: (version: PipelineVersionSummary) => void;
  onCanvasEdited?: () => void;
  /**
   * Runs before an import replaces the canvas: saves pending edits into the
   * active version and throws when that fails (the import then stops). When a
   * saved version is open, returns a function that undoes the import: Main
   * gets back its earlier content and that version is opened again.
   */
  onBeforeImport?: () => Promise<(() => Promise<void>) | null>;
  onActiveVersionChange?: (versionUid: string) => void;
  onActiveVersionNameChange?: (versionName: string) => void;
  onPipelineDescriptionChange?: (description: string) => void;
  onDisplayModeChange?: (advanced: boolean) => void;
  followAssistantDrawing?: boolean;
  workspaceResetKey?: number;
  previewGraphChanges?: boolean;
  onPreviewGraphChangesChange?: (enabled: boolean) => void;
}

/**
 * Imperative handle of FlowCanvas, used by the workspace page (pages/Index.tsx).
 * updateNode and replaceCurrentGraph record an undo step first; syncFromBackend does
 * so only when it is given a graph that differs from the canvas.
 * restoreGraphLocally applies a graph in the browser only and records none.
 */
export interface FlowCanvasRef {
  updateNode: (
    id: string,
    data: Record<string, unknown>,
    options?: { remapSubpipeline?: boolean },
  ) => void;
  syncFromBackend: (
    graphData?: unknown,
    options?: { fitView?: boolean },
  ) => Promise<NormalizedGraph>;
  /** Apply a graph without writing it; polling is paused for backendSyncPauseMs (default 35000 ms). */
  restoreGraphLocally: (
    graphData: unknown,
    backendSyncPauseMs?: number,
  ) => NormalizedGraph;
  /** Stop polling from replacing the canvas for durationMs (default 35000 ms). */
  pauseBackendSync: (durationMs?: number) => void;
  replaceCurrentGraph: (graphData: unknown) => Promise<NormalizedGraph>;
  getCurrentGraph: () => AgentGraphSnapshot;
  getCurrentVersionGraph: () => PipelineVersionGraph;
  openCodeGeneration: (selectedFlowIds?: string[]) => void;
  openTaskPackageImport: () => void;
  /** Add a component library item at a free place in the visible canvas; returns the new step id. */
  addLibraryNode: (nodeData: LibraryNodeInput) => string;
  /**
   * Practice canvas of the guided tour. `beginPractice` puts the user's
   * pipeline aside and shows an empty canvas whose edits are not saved (see
   * practiceCanvas.ts); `endPractice` puts the pipeline back as it was.
   */
  beginPractice: () => void;
  endPractice: () => void;
  /** Empties the practice canvas. Does nothing when practice is off. */
  clearPractice: () => void;
  /** Adds a library item with its top left corner at a point of the window, as a drop does; returns the step id. */
  addLibraryNodeAt: (nodeData: LibraryNodeInput, point: { x: number; y: number }) => string | null;
  /** Moves a step so its top left corner is at a point of the window. */
  moveStepTo: (id: string, point: { x: number; y: number }) => void;
  /** Connects the first output port of one step to the first input port of another, as a drag between ports does. */
  connectSteps: (sourceId: string, targetId: string) => Promise<boolean>;
  /** Number of steps and connections on the canvas. */
  countGraph: () => { nodes: number; edges: number };
}

/** A component library item to place on the canvas: the ReactFlow node type and its initial data. */
export type LibraryNodeInput = { type: string; data: Record<string, unknown> & { type?: string } };

let nodeId = 1;

type TaskPackageReview = { archive: File; report: PackageReport };


const generationModeOptions: Array<{
  value: PipelineScriptGenerationMode;
  title: string;
  description: string;
  icon: typeof Zap;
}> = [
  {
    value: "draft",
    title: "Draft",
    description: "Generate packages and run static syntax, dependency, manifest, and contract checks.",
    icon: Zap,
  },
  {
    value: "validated",
    title: "Validated",
    description: "Execute with attached Source input files and automatically repair validation failures.",
    icon: Database,
  },
];

const ACTIVE_GENERATION_RUN_STORAGE_KEY = "inlumen-active-codegen-run-id";

/**
 * The pipeline canvas. Must be rendered inside a ReactFlowProvider (see WrappedFlowCanvas).
 * Side effects: loads and polls the backend graph, writes each edit to the backend,
 * and keeps nodes, edges and the port display choice in workspace storage.
 */
export const FlowCanvas = forwardRef<FlowCanvasRef, FlowCanvasProps>(({
  onNodeSelect,
  onNodesChange,
  onRemoveEdge,
  isLightMode,
  activeChatbotConfig,
  pipelinePrompt,
  onVersionSaved,
  onCanvasEdited,
  onBeforeImport,
  onActiveVersionChange,
  onActiveVersionNameChange,
  onPipelineDescriptionChange,
  onDisplayModeChange,
  followAssistantDrawing = false,
  workspaceResetKey = 0,
  previewGraphChanges = true,
  onPreviewGraphChangesChange,
}, ref) => {
  const [workspaceStorage] = useState(() => getWorkspaceStorage());
  const downloadedDraftSignatureRef = useRef<string | null>(null);
  const [nodes, setNodes] = useState<Node[]>(() => {
    return readStoredArray<Node>(workspaceStorage, 'ai-flow-nodes', (value): value is Node => !!value && typeof value === 'object' && typeof (value as Node).id === 'string' && !!(value as Node).position && !!(value as Node).data);
  });
  const [edges, setEdges] = useState<Edge[]>(() => {
    return readStoredArray<Edge>(workspaceStorage, 'ai-flow-edges', (value): value is Edge => !!value && typeof value === 'object' && typeof (value as Edge).source === 'string' && typeof (value as Edge).target === 'string');
  });
  const [showPortDetails, setShowPortDetails] = useState(
    () => workspaceStorage.getItem(PORT_DETAILS_STORAGE_KEY) !== 'false',
  );
  const reactFlowWrapper = useRef<HTMLDivElement>(null);
  const [reactFlowInstance, setReactFlowInstance] = useState<ReactFlowInstance | null>(null);
  const nodesInitialized = useNodesInitialized();
  const requestGraphViewportFit = useGraphViewportFit({
    instance: reactFlowInstance,
    nodesInitialized,
    nodeCount: nodes.length,
  });
  const canvasResizeFitTimeoutRef = useRef<number | null>(null);
  // True while the tour's practice canvas is shown. The tour drops steps at
  // points of the window, so the view must not move by itself meanwhile.
  const practicingRef = useRef(false);
  const [practicing, setPracticing] = useState(false);
  const currentGraphLayoutSignature = useMemo(() => graphLayoutSignature(nodes), [nodes]);

  useEffect(() => {
    const element = reactFlowWrapper.current;
    if (!element || typeof ResizeObserver === "undefined") return;

    let previousWidth = element.clientWidth;
    let previousHeight = element.clientHeight;
    const observer = new ResizeObserver(([entry]) => {
      const width = Math.round(entry.contentRect.width);
      const height = Math.round(entry.contentRect.height);
      if (!width || !height || (width === previousWidth && height === previousHeight)) return;
      previousWidth = width;
      previousHeight = height;
      if (canvasResizeFitTimeoutRef.current !== null) {
        window.clearTimeout(canvasResizeFitTimeoutRef.current);
      }
      canvasResizeFitTimeoutRef.current = window.setTimeout(() => {
        if (practicingRef.current) return;
        requestGraphViewportFit({ duration: RESIZE_GRAPH_FIT_DURATION });
        canvasResizeFitTimeoutRef.current = null;
      }, 120);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      if (canvasResizeFitTimeoutRef.current !== null) {
        window.clearTimeout(canvasResizeFitTimeoutRef.current);
        canvasResizeFitTimeoutRef.current = null;
      }
    };
  }, [requestGraphViewportFit]);

  useEffect(() => {
    if (!followAssistantDrawing) return;
    requestGraphViewportFit({ duration: ASSISTANT_GRAPH_FIT_DURATION });
  }, [currentGraphLayoutSignature, followAssistantDrawing, requestGraphViewportFit]);
  const lastSeenUpdatedAtRef = useRef<string | null>(null);
  const graphSettingsRef = useRef<Record<string, unknown>>({});
  const refreshCooldownUntilRef = useRef<number>(0);
  const syncBackoffUntilRef = useRef<number>(0);
  const syncFailureLoggedRef = useRef(false);
  const selectedNodeIdRef = useRef<string | null>(null);
  const [isSaveVersionOpen, setIsSaveVersionOpen] = useState(false);
  const [versionName, setVersionName] = useState("");
  const [isSavingVersion, setIsSavingVersion] = useState(false);
  const undoStackRef = useRef<GraphHistorySnapshot[]>([]);
  const redoStackRef = useRef<GraphHistorySnapshot[]>([]);
  const dragStartSnapshotRef = useRef<GraphHistorySnapshot | null>(null);
  const [historyAvailability, setHistoryAvailability] = useState({
    canUndo: false,
    canRedo: false,
  });
  const [isHistoryRestoring, setIsHistoryRestoring] = useState(false);
  const [isGeneratingScripts, setIsGeneratingScripts] = useState(false);
  const [isCancellingScripts, setIsCancellingScripts] = useState(false);
  const [isStartingGeneration, setIsStartingGeneration] = useState(false);
  const generationCancelRequestedRef = useRef(false);
  const handledGenerationRunsRef = useRef(new Set<string>());
  const [isScriptGenerationOpen, setIsScriptGenerationOpen] = useState(false);
  // Import of a ZIP of code: the question before files are sent, and the summary afterwards.
  const [codeImport, setCodeImport] = useState<{ file: File; request: CodeZipConsentRequest } | null>(null);
  const [codeImportBusy, setCodeImportBusy] = useState(false);
  const [importSummary, setImportSummary] = useState<ArtifactDesign | null>(null);
  const [isValidationOpen, setIsValidationOpen] = useState(false);
  const [scriptGenerationPrompt, setScriptGenerationPrompt] = useState("");
  const [scriptGenerationMode, setScriptGenerationMode] =
    useState<PipelineScriptGenerationMode>("validated");
  const [isTaskPackageGuideOpen, setIsTaskPackageGuideOpen] = useState(false);
  const [taskPackageReview, setTaskPackageReview] = useState<TaskPackageReview | null>(null);
  const [isTaskPackageImporting, setIsTaskPackageImporting] = useState(false);
  const [isTaskPackageValidating, setIsTaskPackageValidating] = useState(false);
  const [scriptGenerationScope, setScriptGenerationScope] =
    useState<PipelineScriptGenerationScope>("missing_changed");
  const [scriptGenerationSelectedFlowIds, setScriptGenerationSelectedFlowIds] =
    useState<string[]>([]);
  const [generationPreflight, setGenerationPreflight] =
    useState<PipelineGenerationPreflight | null>(null);
  const [isGenerationPreflightLoading, setIsGenerationPreflightLoading] =
    useState(false);
  const generationPreflightRequestRef = useRef(0);
  const [generationPreflightError, setGenerationPreflightError] = useState("");
  const [overwriteProtectedCode, setOverwriteProtectedCode] = useState(false);
  const [recentGenerationRuns, setRecentGenerationRuns] =
    useState<PipelineGenerationJob[]>([]);
  const [generationJob, setGenerationJob] = useState<PipelineGenerationJob | null>(null);
  const [generationClockMs, setGenerationClockMs] = useState(() => Date.now());
  const generationHistoryResetVersionRef = useRef(0);
  const resetGenerationHistoryState = useCallback(() => {
    generationHistoryResetVersionRef.current += 1;
    generationCancelRequestedRef.current = false;
    handledGenerationRunsRef.current.clear();
    generationPreflightRequestRef.current += 1;
    workspaceStorage.removeItem(ACTIVE_GENERATION_RUN_STORAGE_KEY);
    setGenerationJob(null);
    setRecentGenerationRuns([]);
    setIsGeneratingScripts(false);
    setIsCancellingScripts(false);
    setIsScriptGenerationOpen(false);
    setGenerationPreflight(null);
    setGenerationPreflightError("");
    setOverwriteProtectedCode(false);
  }, [workspaceStorage]);
  const previousWorkspaceResetKeyRef = useRef(workspaceResetKey);
  useEffect(() => {
    if (previousWorkspaceResetKeyRef.current === workspaceResetKey) return;
    previousWorkspaceResetKeyRef.current = workspaceResetKey;
    resetGenerationHistoryState();
  }, [resetGenerationHistoryState, workspaceResetKey]);
  const rememberGenerationJob = useCallback((job: PipelineGenerationJob) => {
    setGenerationJob(job);
    const runId = generationRunId(job);
    const status = effectiveGenerationStatus(job);
    const awaitingPersistence = status === "valid" && job.persistence?.status === "pending";
    const complete = GENERATION_TERMINAL_STATUSES.has(status) && !awaitingPersistence;
    if (runId) {
      setRecentGenerationRuns((current) => [
        job,
        ...current.filter((item) => generationRunId(item) !== runId),
      ].slice(0, 8));
    }
    if (runId) {
      if (complete) {
        workspaceStorage.removeItem(ACTIVE_GENERATION_RUN_STORAGE_KEY);
      } else {
        workspaceStorage.setItem(ACTIVE_GENERATION_RUN_STORAGE_KEY, runId);
      }
    }
    setIsGeneratingScripts(!complete);
  }, [workspaceStorage]);
  const activeGenerationRunId = String(
    generationJob?.run_id || generationJob?.generation_run?.run_id || "",
  ).trim();
  const activeGenerationStatus = effectiveGenerationStatus(generationJob);
  const activeGenerationPersistenceStatus = generationJob?.persistence?.status;
  const uploadedSampleDataAvailable = hasUploadedSampleData(nodes);
  const designValidation = useMemo(
    () => validateGraph(nodes, edges, { mode: "draft" }),
    [edges, nodes],
  );
  const displayedNodes = useMemo(() => nodes.map((node) => ({
    ...node,
    data: {
      ...node.data,
      validation_issues: designValidation.byNode[String(node.id)] || [],
      connected_ports: {
        inputs: edges
          .filter((edge) => String(edge.target) === String(node.id) && edge.targetHandle)
          .map((edge) => String(edge.targetHandle)),
        outputs: edges
          .filter((edge) => String(edge.source) === String(node.id) && edge.sourceHandle)
          .map((edge) => String(edge.sourceHandle)),
      },
    },
  })), [designValidation.byNode, edges, nodes]);
  const displayedNodesRef = useRef(displayedNodes);
  displayedNodesRef.current = displayedNodes;
  const displayedEdges = useMemo(() => edges.map((edge) => {
    const issues = designValidation.issues.filter((issue) => issue.edgeId === String(edge.id || ""));
    const hasError = issues.some((issue) => issue.severity === "error");
    const hasWarning = issues.some((issue) => issue.severity === "warning");
    if (!hasError && !hasWarning) return edge;
    const color = hasError ? "#ef4444" : "#f59e0b";
    return {
      ...edge,
      style: { ...edge.style, stroke: color, strokeWidth: 2.5 },
      markerEnd: {
        type: MarkerType.ArrowClosed,
        width: 12,
        height: 12,
        color,
      },
    };
  }), [designValidation.issues, edges]);
  const validationErrors = designValidation.issues.filter((issue) => issue.severity === "error").length;
  const validationWarnings = designValidation.issues.filter((issue) => issue.severity === "warning").length;
  const selectedNodeFeedbackSignature = (() => {
    const selectedNodeId = selectedNodeIdRef.current;
    if (!selectedNodeId) return "";
    const selected = displayedNodes.find((node) => node.id === selectedNodeId);
    return selected ? JSON.stringify({
      validation_issues: selected.data.validation_issues,
      connected_ports: selected.data.connected_ports,
    }) : "missing";
  })();

  // Keep inspector feedback current without replacing its editable node data on
  // every keystroke. This only runs when validation or connection state changes.
  useEffect(() => {
    const selectedNodeId = selectedNodeIdRef.current;
    if (!selectedNodeId || !selectedNodeFeedbackSignature) return;
    const refreshedSelection = displayedNodesRef.current.find((node) => node.id === selectedNodeId) || null;
    onNodeSelect(refreshedSelection, { openInspector: false });
  }, [onNodeSelect, selectedNodeFeedbackSignature]);

  useEffect(() => {
    if (!uploadedSampleDataAvailable && scriptGenerationMode === "validated") {
      setScriptGenerationMode("draft");
    }
  }, [scriptGenerationMode, uploadedSampleDataAvailable]);

  const markLocalWrite = useCallback((ms = 800) => {
    refreshCooldownUntilRef.current = Date.now() + ms;
  }, []);

  const pauseBackendSync = useCallback((durationMs = 35000) => {
    refreshCooldownUntilRef.current = Math.max(
      refreshCooldownUntilRef.current,
      Date.now() + durationMs,
    );
  }, []);

  const scheduleSyncRetry = useCallback((label: string, error: unknown) => {
    if (!syncFailureLoggedRef.current) {
      console.warn(`[FlowCanvas.tsx] ${label}:`, error);
      syncFailureLoggedRef.current = true;
    }
    syncBackoffUntilRef.current = Date.now() + 15000;
  }, []);

  const markSyncHealthy = useCallback(() => {
    syncFailureLoggedRef.current = false;
    syncBackoffUntilRef.current = 0;
  }, []);

  const syncHistoryAvailability = useCallback(() => {
    setHistoryAvailability({
      canUndo: undoStackRef.current.length > 0,
      canRedo: redoStackRef.current.length > 0,
    });
  }, []);

  const currentViewport = useCallback(
    () => normalizeViewport(reactFlowInstance?.toObject().viewport),
    [reactFlowInstance],
  );

  const createHistorySnapshot = useCallback(
    () => buildGraphHistorySnapshot(
      nodes,
      edges,
      currentViewport(),
      lastSeenUpdatedAtRef.current,
    ),
    [currentViewport, edges, nodes],
  );

  const pushHistorySnapshot = useCallback((
    snapshot?: GraphHistorySnapshot,
    options?: { coalesceKey?: string },
  ) => {
    const now = Date.now();
    const entry = {
      ...(snapshot ?? createHistorySnapshot()),
      coalesceKey: options?.coalesceKey,
      timestamp: now,
    };
    const last = undoStackRef.current[undoStackRef.current.length - 1];

    if (last?.signature === entry.signature) {
      last.timestamp = now;
      syncHistoryAvailability();
      return;
    }

    if (
      options?.coalesceKey
      && last?.coalesceKey === options.coalesceKey
      && now - last.timestamp < GRAPH_HISTORY_COALESCE_MS
    ) {
      last.timestamp = now;
      return;
    }

    undoStackRef.current = [
      ...undoStackRef.current,
      entry,
    ].slice(-GRAPH_HISTORY_LIMIT);
    redoStackRef.current = [];
    syncHistoryAvailability();
  }, [createHistorySnapshot, syncHistoryAvailability]);

  const applyGraph = useCallback((data: unknown, normalizedGraph?: NormalizedGraph) => {
    if (!acknowledgeGraphRead(data)) throw new Error('A newer graph is already loaded.');
    const g = normalizedGraph ?? normalizeGraph(data);
    const pipeline = data && typeof data === "object"
      ? (data as { pipeline?: { active_version_uid?: unknown; active_version_name?: unknown; description?: unknown } }).pipeline
      : null;
    if (typeof pipeline?.active_version_uid === "string" && pipeline.active_version_uid.trim()) {
      onActiveVersionChange?.(pipeline.active_version_uid);
    }
    if (typeof pipeline?.active_version_name === "string" && pipeline.active_version_name.trim()) {
      onActiveVersionNameChange?.(pipeline.active_version_name);
    }
    if (typeof pipeline?.description === "string") {
      onPipelineDescriptionChange?.(pipeline.description);
    }
    setNodes(g.nodes);
    setEdges(g.edges);
    lastSeenUpdatedAtRef.current = g.updated_at;
    graphSettingsRef.current = g.settings ?? {};
    nodeId = getNextNumericNodeId(g.nodes, nodeId);

    const selectedNodeId = selectedNodeIdRef.current;
    if (selectedNodeId) {
      const refreshedSelection = g.nodes.find((node) => node.id === selectedNodeId) || null;
      selectedNodeIdRef.current = refreshedSelection?.id ?? null;
      onNodeSelect(refreshedSelection, { openInspector: false });
    }

    return g;
  }, [onActiveVersionChange, onActiveVersionNameChange, onNodeSelect, onPipelineDescriptionChange]);

  const fetchGraphAndApply = useCallback(async (recovering = false) => {
    // An explicit recovery drops the local edits, so it is only stale when a
    // write reached the server meanwhile; a background refresh is stale as
    // soon as any write was queued.
    const readTicket = recovering ? graphRecoveryTicket : graphReadTicket;
    const ticket = readTicket();
    const data = await fetchPipelineGraph();
    const writing = recovering ? hasWriteInFlight() : getPersistenceState().pending > 0;
    if (ticket !== readTicket() || writing || (!recovering && getPersistenceState().error)) {
      throw new Error('Graph refresh paused to preserve unsaved edits.');
    }
    return applyGraph(data);
  }, [applyGraph]);

  const syncFromBackend = useCallback(async (
    graphData?: unknown,
    options?: { fitView?: boolean },
  ) => {
    try {
      let graph: NormalizedGraph;
      if (graphData == null) {
        graph = await fetchGraphAndApply();
      } else {
        const normalizedGraph = normalizeGraph(graphData);
        const incomingSignature = graphHistorySignature(normalizedGraph.nodes, normalizedGraph.edges);
        const currentSnapshot = createHistorySnapshot();
        if (incomingSignature !== currentSnapshot.signature) {
          pushHistorySnapshot(currentSnapshot);
        }
        // Agent responses do not carry the graph read metadata/ETag. Refresh both
        // together before a subsequent autosave can submit an obsolete revision.
        graph = await fetchGraphAndApply();
      }
      if (options?.fitView) {
        requestGraphViewportFit();
      }
      markSyncHealthy();
      return graph;
    } catch (error) {
      scheduleSyncRetry("Explicit graph sync failed", error);
      throw error;
    }
  }, [
    createHistorySnapshot,
    fetchGraphAndApply,
    markSyncHealthy,
    pushHistorySnapshot,
    requestGraphViewportFit,
    scheduleSyncRetry,
  ]);

  const restoreGraphLocally = useCallback((
    graphData: unknown,
    backendSyncPauseMs = 35000,
  ) => {
    const graph = normalizeGraph(graphData);
    pauseBackendSync(backendSyncPauseMs);
    return applyGraph(graphData, graph);
  }, [applyGraph, pauseBackendSync]);

  const replaceCurrentGraph = useCallback(async (graphData: unknown) => {
    const graph = normalizeGraph(graphData);
    pushHistorySnapshot();
    onCanvasEdited?.();
    markLocalWrite(1500);
    await rebuildBackendFromFlow(graph.nodes, graph.edges, graph.settings);
    selectedNodeIdRef.current = null;
    onNodeSelect(null);
    requestGraphViewportFit();
    applyGraph(graph, graph);
    return graph;
  }, [
    applyGraph,
    markLocalWrite,
    onCanvasEdited,
    onNodeSelect,
    pushHistorySnapshot,
    requestGraphViewportFit,
  ]);

  const getCurrentGraph = useCallback(() => {
    return createAgentGraphSnapshot(normalizeGraph({
      updated_at: lastSeenUpdatedAtRef.current,
      nodes,
      edges,
    }));
  }, [edges, nodes]);

  useEffect(() => {
    let cancelled = false;
    let polling = true;
    const initialLoad = async () => {
      try {
        await fetchGraphAndApply();
        markSyncHealthy();
      } catch (e) {
        scheduleSyncRetry("Initial pipeline graph fetch failed", e);
      } finally { polling = false; }
    };
    const tick = async () => {
      if (polling || getPersistenceState().pending || getPersistenceState().error) return;
      polling = true;
      try {
        if (
          Date.now() < refreshCooldownUntilRef.current ||
          Date.now() < syncBackoffUntilRef.current
        ) {
          return;
        }
        const updatedAt = await fetchPipelineUpdatedAt();
        if (cancelled) return;
        markSyncHealthy();
        if (updatedAt !== lastSeenUpdatedAtRef.current) {
          const ticket = graphReadTicket();
          const data = await fetchPipelineGraph();
          // An edit/save can begin while the read is in flight. Preserve it.
          if (cancelled || ticket !== graphReadTicket() || getPersistenceState().pending
            || getPersistenceState().error || Date.now() < refreshCooldownUntilRef.current) return;
          applyGraph(data);
        }
      } catch (e) {
        scheduleSyncRetry("Backend poll tick failed", e);
      } finally { polling = false; }
    };
    // Load once at mount, then poll
    initialLoad();
    const stop = startPolling(tick);
    return () => {
      cancelled = true;
      stop();
    };
  }, [
    fetchGraphAndApply,
    markSyncHealthy,
    scheduleSyncRetry,
    applyGraph,
  ]);

  useEffect(() => {
    let disposed = false;
    const restoreGenerationRun = async () => {
      const resetVersion = generationHistoryResetVersionRef.current;
      const rememberedRunId = String(
        workspaceStorage.getItem(ACTIVE_GENERATION_RUN_STORAGE_KEY) || "",
      ).trim();
      let restored: PipelineGenerationJob | null = null;
      if (rememberedRunId) {
        try {
          restored = await fetchPipelineScriptGenerationRun(rememberedRunId);
        } catch (error) {
          console.warn(
            "[FlowCanvas.tsx] Could not restore remembered generation run:",
            error,
          );
        }
      }
      if (restored && !isRestorableGenerationRun(restored)) {
        workspaceStorage.removeItem(ACTIVE_GENERATION_RUN_STORAGE_KEY);
        restored = null;
      }
      if (!restored) {
        try {
          const runs = await listPipelineScriptGenerationRuns(20);
          restored = runs.find(isRestorableGenerationRun) || null;
        } catch (error) {
          console.warn(
            "[FlowCanvas.tsx] Could not discover background generation runs:",
            error,
          );
        }
      }
      if (
        !disposed
        && restored
        && resetVersion === generationHistoryResetVersionRef.current
      ) {
        rememberGenerationJob(restored);
      }
    };
    void restoreGenerationRun();
    return () => {
      disposed = true;
    };
  }, [workspaceStorage, rememberGenerationJob]);

  useEffect(() => {
    const runId = activeGenerationRunId;
    if (!runId) return;
    const status = activeGenerationStatus;
    const needsFinalization =
      status === "valid" && activeGenerationPersistenceStatus === "pending";
    if (GENERATION_TERMINAL_STATUSES.has(status) && !needsFinalization) return;

    let disposed = false;
    let requestInFlight = false;
    const resetVersion = generationHistoryResetVersionRef.current;
    const refresh = async () => {
      if (requestInFlight) return;
      requestInFlight = true;
      try {
        const latest = await fetchPipelineScriptGenerationRun(runId);
        if (
          !disposed
          && resetVersion === generationHistoryResetVersionRef.current
        ) {
          rememberGenerationJob(latest);
        }
      } catch (error) {
        if (!disposed) {
          console.warn("[FlowCanvas.tsx] Generation progress refresh failed:", error);
        }
      } finally {
        requestInFlight = false;
      }
    };
    void refresh();
    const intervalId = window.setInterval(() => {
      void refresh();
    }, isScriptGenerationOpen ? 750 : 1500);
    return () => {
      disposed = true;
      window.clearInterval(intervalId);
    };
  }, [
    activeGenerationPersistenceStatus,
    activeGenerationRunId,
    activeGenerationStatus,
    isScriptGenerationOpen,
    rememberGenerationJob,
  ]);

  useEffect(() => {
    if (!isGeneratingScripts) return;
    setGenerationClockMs(Date.now());
    const intervalId = window.setInterval(() => setGenerationClockMs(Date.now()), 1000);
    return () => window.clearInterval(intervalId);
  }, [isGeneratingScripts]);

  useEffect(() => {
    if (!generationJob) return;
    const runId = String(
      generationJob.run_id || generationJob.generation_run?.run_id || "",
    ).trim();
    const status = effectiveGenerationStatus(generationJob);
    if (!runId || !GENERATION_TERMINAL_STATUSES.has(status)) return;
    if (status === "valid" && generationJob.persistence?.status === "pending") return;
    setIsGeneratingScripts(false);
    if (handledGenerationRunsRef.current.has(runId)) return;
    handledGenerationRunsRef.current.add(runId);

    if (status === "valid" && generationJob.persistence?.status === "persisted") {
      const persistedResult = generationJob.persistence?.result as
        | { nodes?: unknown[] }
        | undefined;
      const generatedCount = Array.isArray(persistedResult?.nodes)
        ? persistedResult.nodes.length
        : 0;
      markLocalWrite(5000);
      void fetchGraphAndApply()
        .then(() => {
          toast.success("Runtime scripts generated", {
            description: `${generatedCount} node bundle${generatedCount === 1 ? "" : "s"} generated in the background.`,
          });
        })
        .catch((error) => {
          console.error("[FlowCanvas.tsx] Generated graph refresh failed:", error);
          toast.error("Scripts generated, but the graph could not be refreshed", {
            description: error instanceof Error ? error.message : "Unknown error",
          });
        });
      return;
    }
    if (status !== "cancelled") {
      toast.error("Script generation failed", {
        description: generationFailureMessage(generationJob),
      });
    }
  }, [fetchGraphAndApply, generationJob, markLocalWrite]);

  const updateNode = useCallback((
    id: string,
    data: Record<string, unknown>,
    options?: { remapSubpipeline?: boolean },
  ) => {
    pushHistorySnapshot(undefined, { coalesceKey: `node:${id}:properties` });
    onCanvasEdited?.();
    markLocalWrite(1200);
    const existingNode = nodes.find((node) => String(node.id) === String(id));
    const isConfiguredSubpipeline = existingNode
      && normalizeType(data.type ?? existingNode.data?.type) === "subpipeline"
      && data.ports;
    const nextNode = existingNode
      ? { ...existingNode, data: { ...existingNode.data, ...data } }
      : null;
    setNodes((nds) =>
      nds.map((node) => {
        if (node.id === id) {
          return { ...node, data: { ...node.data, ...data } };
        }
        return node;
      })
    );
    if (isConfiguredSubpipeline && nextNode && options?.remapSubpipeline !== false) {
      const previousPorts = normalizeNodePorts(existingNode.data?.ports, "subpipeline");
      const nextPorts = normalizeNodePorts(data.ports, "subpipeline");
      const remappedEdges = remapSubpipelineParentEdges(id, edges, previousPorts, nextPorts);
      const changedEdges = remappedEdges.flatMap((edge, index) => (
        edge.sourceHandle !== edges[index].sourceHandle
        || edge.targetHandle !== edges[index].targetHandle
          ? [{ previous: edges[index], next: edge }]
          : []
      ));
      if (changedEdges.length > 0) {
        setEdges(remappedEdges);
        void rebuildBackendFromFlow(
          nodes.map((node) => node.id === id ? nextNode : node), remappedEdges,
        ).catch(reportPersistenceError);
      }
    }
  }, [edges, markLocalWrite, nodes, onCanvasEdited, pushHistorySnapshot]);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const taskPackageInputRef = useRef<HTMLInputElement | null>(null);
  const triggerImport = () => fileInputRef.current?.click();
  const triggerTaskPackageImport = useCallback(() => taskPackageInputRef.current?.click(), []);
  const openTaskPackageImport = useCallback(() => setIsTaskPackageGuideOpen(true), []);

  const taskPackageExample = useMemo(() => {
    const tasks = nodes.filter(node => normalizeType(node.data?.type) === 'task');
    const folders = tasks.length ? tasks.map(node => taskPackageFolder(node.id, node.data?.label).slice('nodes/'.length)) : ['Task name--node-id'];
    const lines = ['pipeline-code.zip', '└── nodes/'];
    folders.forEach((folder, index) => {
      const last = index === folders.length - 1;
      const indent = last ? '        ' : '    │   ';
      lines.push(`    ${last ? '└' : '├'}── ${folder}/`, `${indent}├── main.py`, `${indent}├── inlumen.task.json`, `${indent}└── requirements.txt  (optional)`);
    });
    return lines.join("\n");
  }, [nodes]);

  const importTaskPackages = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const archive = event.target.files?.[0]; event.target.value = '';
    if (!archive) return;
    setIsTaskPackageGuideOpen(false);
    setIsTaskPackageValidating(true);
    const notification = toast.loading('Checking code ZIP…');
    try {
      const report = await checkTaskPackages(archive);
      setTaskPackageReview({archive, report});
    } catch (e) {
      setTaskPackageReview(null);
      toast.error('Could not validate code ZIP', {description: e instanceof Error ? e.message : 'Invalid ZIP'});
    }
    finally { toast.dismiss(notification); setIsTaskPackageValidating(false); }
  };
  const mapTaskPackage = async (folder: string, nodeId: string) => {
    if (!taskPackageReview) return;
    setIsTaskPackageValidating(true);
    try {
      const mappings = Object.fromEntries(taskPackageReview.report.packages.filter(p => p.node_id).map(p => [p.folder, p.node_id! ]));
      mappings[folder] = nodeId;
      const report = await checkTaskPackages(taskPackageReview.archive, mappings);
      setTaskPackageReview({...taskPackageReview, report});
    } catch(e) { toast.error(e instanceof Error ? e.message : 'Mapping failed'); }
    finally { setIsTaskPackageValidating(false); }
  };
  const recheckTaskPackages = async () => {
    if (!taskPackageReview) return;
    setIsTaskPackageValidating(true);
    try {
      const mappings = Object.fromEntries(taskPackageReview.report.packages.filter(p => p.node_id).map(p => [p.folder, p.node_id!]));
      const report = await checkTaskPackages(taskPackageReview.archive, mappings);
      setTaskPackageReview({ ...taskPackageReview, report });
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Validation failed'); }
    finally { setIsTaskPackageValidating(false); }
  };
  const copyTaskPackageRepairPrompt = async () => {
    if (!taskPackageReview) return;
    try {
      await copyExternalPrompt(taskPackageReview.report);
      toast.success('Repair prompt copied', { description: 'Paste it into your coding assistant and attach the original ZIP.' });
    } catch (e) { toast.error(e instanceof Error ? e.message : 'Could not copy repair prompt'); }
  };
  const confirmTaskPackageImport = async () => {
    if (!taskPackageReview?.report.valid || isTaskPackageValidating || isTaskPackageImporting) return;
    setIsTaskPackageImporting(true);
    try {
      await commitTaskPackages(taskPackageReview.archive, taskPackageReview.report);
      await syncFromBackend();
      toast.success('Packages validated and imported', {description:'Run the pipeline to verify model availability and execution.'});
      setTaskPackageReview(null);
    } catch(e) {
      if (e instanceof PackageImportError && e.requiresRevalidation) {
        setTaskPackageReview(current => current ? { ...current, report: e.report || { ...current.report, valid: false, errors: [{ message: e.message }] } } : current);
      }
      toast.error('Import failed', {description:e instanceof Error ? e.message : 'Import failed'});
    }
    finally { setIsTaskPackageImporting(false); }
  };

  const createSerializableFlow = useCallback((): PipelineVersionGraph => {
    const viewport = reactFlowInstance?.toObject().viewport ?? { x: 0, y: 0, zoom: 1 };
    return {
      updated_at: lastSeenUpdatedAtRef.current,
      settings: graphSettingsRef.current,
      nodes: nodes.map((node) => {
        const data = { ...(node.data || {}) };
        delete data.file_buckets;
        delete data.validation_issues;
        delete data.connected_ports;
        if (Array.isArray(data.files)) {
          data.files = data.files
            .map((file: unknown) => getSnapshotFileRef(file))
            .filter(Boolean);
        }
        return {
          ...node,
          data,
        };
      }),
      edges,
      viewport,
    };
  }, [edges, nodes, reactFlowInstance]);

  const applyHistorySnapshot = useCallback(async (
    snapshot: GraphHistorySnapshot,
    direction: "undo" | "redo",
    sourceSnapshot: GraphHistorySnapshot,
  ) => {
    const nextNodes = cleanHistoryNodes(snapshot.nodes);
    const nextEdges = cleanHistoryEdges(snapshot.edges);

    markLocalWrite(1500);
    setNodes(nextNodes);
    setEdges(nextEdges);
    lastSeenUpdatedAtRef.current = snapshot.updated_at;
    nodeId = getNextNumericNodeId(nextNodes, 1);

    const selectedNodeId = selectedNodeIdRef.current;
    const refreshedSelection = selectedNodeId
      ? nextNodes.find((node) => node.id === selectedNodeId) || null
      : null;
    selectedNodeIdRef.current = refreshedSelection?.id ?? null;
    onNodeSelect(refreshedSelection, { openInspector: false });

    if (reactFlowInstance) {
      reactFlowInstance.setViewport(snapshot.viewport);
    }

    await restoreBackendGraphHistory(
      {
        nodes: nextNodes,
        edges: nextEdges,
        viewport: snapshot.viewport,
      },
      direction,
      {
        source_snapshot_fingerprint: graphHistoryFingerprint(sourceSnapshot.signature),
        target_snapshot_fingerprint: graphHistoryFingerprint(snapshot.signature),
        source_node_count: sourceSnapshot.nodes.length,
        source_edge_count: sourceSnapshot.edges.length,
        target_node_count: nextNodes.length,
        target_edge_count: nextEdges.length,
        source_snapshot_timestamp: new Date(sourceSnapshot.timestamp).toISOString(),
        target_snapshot_timestamp: new Date(snapshot.timestamp).toISOString(),
      },
    );
    onCanvasEdited?.();
  }, [markLocalWrite, onCanvasEdited, onNodeSelect, reactFlowInstance]);

  const undoGraphChange = useCallback(async () => {
    const snapshot = undoStackRef.current.pop();
    if (!snapshot) return;

    const sourceSnapshot = createHistorySnapshot();
    redoStackRef.current = [
      ...redoStackRef.current,
      sourceSnapshot,
    ].slice(-GRAPH_HISTORY_LIMIT);
    syncHistoryAvailability();

    try {
      setIsHistoryRestoring(true);
      await applyHistorySnapshot(snapshot, "undo", sourceSnapshot);
      toast.success("Undo applied", {
        description: "The previous graph snapshot has been restored.",
      });
    } catch (error) {
      console.error("[FlowCanvas.tsx] Undo failed:", error);
      toast.error("Undo failed", {
        description: error instanceof Error ? error.message : "Could not restore the previous graph.",
      });
    } finally {
      setIsHistoryRestoring(false);
      syncHistoryAvailability();
    }
  }, [applyHistorySnapshot, createHistorySnapshot, syncHistoryAvailability]);

  const redoGraphChange = useCallback(async () => {
    const snapshot = redoStackRef.current.pop();
    if (!snapshot) return;

    const sourceSnapshot = createHistorySnapshot();
    undoStackRef.current = [
      ...undoStackRef.current,
      sourceSnapshot,
    ].slice(-GRAPH_HISTORY_LIMIT);
    syncHistoryAvailability();

    try {
      setIsHistoryRestoring(true);
      await applyHistorySnapshot(snapshot, "redo", sourceSnapshot);
      toast.success("Redo applied", {
        description: "The next graph snapshot has been restored.",
      });
    } catch (error) {
      console.error("[FlowCanvas.tsx] Redo failed:", error);
      toast.error("Redo failed", {
        description: error instanceof Error ? error.message : "Could not restore the next graph.",
      });
    } finally {
      setIsHistoryRestoring(false);
      syncHistoryAvailability();
    }
  }, [applyHistorySnapshot, createHistorySnapshot, syncHistoryAvailability]);

  const loadGenerationPreflight = useCallback(async (
    scope: PipelineScriptGenerationScope,
    selectedFlowIds: string[],
  ) => {
    const requestId = ++generationPreflightRequestRef.current;
    setIsGenerationPreflightLoading(true);
    setGenerationPreflightError("");
    try {
      const prepared = await preparePipelineScriptGeneration({
        scope,
        selectedFlowIds,
      });
      if (requestId !== generationPreflightRequestRef.current) return;
      setGenerationPreflight(prepared);
    } catch (error) {
      if (requestId !== generationPreflightRequestRef.current) return;
      setGenerationPreflight(null);
      setGenerationPreflightError(
        error instanceof Error ? error.message : "Could not inspect the pipeline.",
      );
    } finally {
      if (requestId === generationPreflightRequestRef.current) {
        setIsGenerationPreflightLoading(false);
      }
    }
  }, []);

  const loadRecentGenerationRuns = useCallback(async () => {
    const resetVersion = generationHistoryResetVersionRef.current;
    try {
      const runs = await listPipelineScriptGenerationRuns(8);
      if (resetVersion === generationHistoryResetVersionRef.current) {
        setRecentGenerationRuns(runs);
      }
    } catch (error) {
      console.warn("[FlowCanvas.tsx] Could not load generation history:", error);
    }
  }, []);

  const openCodeGeneration = useCallback((selectedFlowIds: string[] = []) => {
    if (isGeneratingScripts) {
      setIsScriptGenerationOpen(true);
      return;
    }
    const normalizedSelectedIds = Array.from(new Set(
      selectedFlowIds.map((flowId) => String(flowId).trim()).filter(Boolean),
    ));
    const nextScope: PipelineScriptGenerationScope = normalizedSelectedIds.length > 0
      ? "selected"
      : "missing_changed";
    setScriptGenerationSelectedFlowIds(normalizedSelectedIds);
    setScriptGenerationScope(nextScope);
    setScriptGenerationPrompt("");
    setScriptGenerationMode(uploadedSampleDataAvailable ? "validated" : "draft");
    setOverwriteProtectedCode(false);
    setGenerationJob(null);
    generationPreflightRequestRef.current += 1;
    setGenerationPreflight(null);
    setIsGenerationPreflightLoading(true);
    setGenerationPreflightError("");
    setIsScriptGenerationOpen(true);
    void loadRecentGenerationRuns();
  }, [
    isGeneratingScripts,
    loadRecentGenerationRuns,
    uploadedSampleDataAvailable,
  ]);

  useEffect(() => {
    if (!isScriptGenerationOpen || isGeneratingScripts || generationJob) return;
    void loadGenerationPreflight(
      scriptGenerationScope,
      scriptGenerationSelectedFlowIds,
    );
  }, [
    generationJob,
    isGeneratingScripts,
    isScriptGenerationOpen,
    loadGenerationPreflight,
    scriptGenerationScope,
    scriptGenerationSelectedFlowIds,
  ]);

  // Shared by drag and drop and by the keyboard path of the component library.
  const insertLibraryNode = useCallback((nodeData: LibraryNodeInput, position: { x: number; y: number }) => {
    const newNode = {
      id: `${nodeId++}`,
      type: nodeData.type,
      position,
      data: {
        ...nodeData.data,
        ...(nodeData.data.type === 'source' ? { content: '{input}' } : {}),
      },
    };

    pushHistorySnapshot();
    onCanvasEdited?.();
    setNodes((nds) => {
      const updated = nds.concat(newNode);
      markLocalWrite(800);
      return updated;
    });
    void addNodeToBackend(newNode).catch(reportPersistenceError);
    return newNode.id;
  }, [markLocalWrite, onCanvasEdited, pushHistorySnapshot]);

  const addLibraryNode = useCallback((nodeData: LibraryNodeInput) => {
    const bounds = reactFlowWrapper.current?.getBoundingClientRect();
    const start = reactFlowInstance && bounds
      ? reactFlowInstance.project({ x: Math.max(24, bounds.width / 2 - 110), y: Math.max(24, bounds.height / 3 - 45) })
      : { x: 150, y: 150 };
    const position = findFreeNodePosition(start, nodes.map((node) => node.position));
    return insertLibraryNode(nodeData, position);
  }, [insertLibraryNode, nodes, reactFlowInstance]);

  // The user's pipeline while the practice canvas is shown.
  const practiceStashRef = useRef<{
    nodes: Node[];
    edges: Edge[];
    viewport: ReturnType<ReactFlowInstance['getViewport']> | null;
    undo: GraphHistorySnapshot[];
    redo: GraphHistorySnapshot[];
  } | null>(null);

  const beginPractice = useCallback(() => {
    if (practiceStashRef.current) return;
    practiceStashRef.current = {
      nodes,
      edges,
      viewport: reactFlowInstance?.getViewport() ?? null,
      undo: undoStackRef.current,
      redo: redoStackRef.current,
    };
    setPracticeCanvasActive(true);
    practicingRef.current = true;
    setPracticing(true);
    // The server copy is not read while practising: it would replace the practice canvas.
    refreshCooldownUntilRef.current = Number.POSITIVE_INFINITY;
    undoStackRef.current = [];
    redoStackRef.current = [];
    syncHistoryAvailability();
    selectedNodeIdRef.current = null;
    onNodeSelect(null);
    setNodes([]);
    setEdges([]);
    const width = reactFlowWrapper.current?.getBoundingClientRect().width ?? 1000;
    reactFlowInstance?.setViewport({ x: 0, y: 0, zoom: Math.min(1, Math.max(0.55, width / 1100)) });
  }, [edges, nodes, onNodeSelect, reactFlowInstance, syncHistoryAvailability]);

  const endPractice = useCallback(() => {
    const stash = practiceStashRef.current;
    if (!stash) return;
    practiceStashRef.current = null;
    selectedNodeIdRef.current = null;
    onNodeSelect(null);
    setNodes(stash.nodes);
    setEdges(stash.edges);
    undoStackRef.current = stash.undo;
    redoStackRef.current = stash.redo;
    syncHistoryAvailability();
    if (stash.viewport) reactFlowInstance?.setViewport(stash.viewport);
    setPracticeCanvasActive(false);
    practicingRef.current = false;
    setPracticing(false);
    // Nothing was written, so the next poll finds the graph unchanged.
    refreshCooldownUntilRef.current = Date.now() + 800;
  }, [onNodeSelect, reactFlowInstance, syncHistoryAvailability]);

  // Leaving the page while practising must not keep graph writes switched off.
  useEffect(() => () => {
    if (practiceStashRef.current) setPracticeCanvasActive(false);
  }, []);

  const clearPractice = useCallback(() => {
    if (!practiceStashRef.current) return;
    selectedNodeIdRef.current = null;
    onNodeSelect(null);
    setNodes([]);
    setEdges([]);
  }, [onNodeSelect]);

  const flowPointAt = useCallback((point: { x: number; y: number }) => {
    const bounds = reactFlowWrapper.current?.getBoundingClientRect();
    if (!bounds || !reactFlowInstance) return null;
    return reactFlowInstance.project({ x: point.x - bounds.left, y: point.y - bounds.top });
  }, [reactFlowInstance]);

  const addLibraryNodeAt = useCallback((nodeData: LibraryNodeInput, point: { x: number; y: number }) => {
    const position = flowPointAt(point);
    return position ? insertLibraryNode(nodeData, position) : null;
  }, [flowPointAt, insertLibraryNode]);

  const moveStepTo = useCallback((id: string, point: { x: number; y: number }) => {
    const position = flowPointAt(point);
    if (!position) return;
    setNodes((current) => current.map((node) => (node.id === id ? { ...node, position } : node)));
  }, [flowPointAt]);

  const countGraph = useCallback(() => ({ nodes: nodes.length, edges: edges.length }), [edges.length, nodes.length]);

  // Uses onConnect, which is defined further down.
  const connectStepsRef = useRef<FlowCanvasRef['connectSteps']>(async () => false);

  useImperativeHandle(ref, () => ({
    addLibraryNode,
    beginPractice,
    endPractice,
    clearPractice,
    addLibraryNodeAt,
    moveStepTo,
    connectSteps: (sourceId, targetId) => connectStepsRef.current(sourceId, targetId),
    countGraph,
    updateNode,
    syncFromBackend,
    restoreGraphLocally,
    pauseBackendSync,
    replaceCurrentGraph,
    getCurrentGraph,
    getCurrentVersionGraph: createSerializableFlow,
    openCodeGeneration,
    openTaskPackageImport,
  }), [
    addLibraryNode,
    addLibraryNodeAt,
    beginPractice,
    clearPractice,
    countGraph,
    endPractice,
    moveStepTo,
    createSerializableFlow,
    getCurrentGraph,
    openCodeGeneration,
    openTaskPackageImport,
    pauseBackendSync,
    replaceCurrentGraph,
    restoreGraphLocally,
    syncFromBackend,
    updateNode,
  ]);

  useEffect(() => {
    // The practice canvas of the tour is not kept.
    if (isPracticeCanvasActive()) return;
    workspaceStorage.setItem('ai-flow-nodes', JSON.stringify(nodes));
    workspaceStorage.setItem('ai-flow-edges', JSON.stringify(edges));
  }, [workspaceStorage, nodes, edges]);

  useEffect(() => {
    workspaceStorage.setItem(PORT_DETAILS_STORAGE_KEY, String(showPortDetails));
    onDisplayModeChange?.(showPortDetails);
  }, [workspaceStorage, onDisplayModeChange, showPortDetails]);

  useEffect(() => {
    if (onNodesChange) onNodesChange(nodes);
  }, [nodes, onNodesChange]);

  const onNodesChangeInternal = useCallback(
    (changes: NodeChange[]) => {
      // ReactFlow also emits position events when a click starts/ends a drag
      // without moving. Selection and drag bookkeeping are not graph edits.
      const positionChanged = (change: NodeChange) => {
        if (change.type !== 'position' || !change.position) return false;
        const current = nodes.find((node) => node.id === change.id);
        return current && (current.position.x !== change.position.x || current.position.y !== change.position.y);
      };
      const hasGraphEdit = changes.some((change) => (
        change.type !== 'select'
        && change.type !== 'dimensions'
        && change.type !== 'position'
      ));
      if (hasGraphEdit) {
        pushHistorySnapshot();
      }
      if (hasGraphEdit || changes.some(positionChanged)) {
        onCanvasEdited?.();
      }
      const removedNodeIds = changes
        .filter(change => change.type === 'remove')
        .map(change => change.id);

      removedNodeIds.forEach((id) => {
        markLocalWrite(800);
        void deleteNodeFromBackend(id).catch(reportPersistenceError);
      });

      setNodes((currentNodes) => {
        const nextNodes = applyNodeChanges(changes, currentNodes);
        if (removedNodeIds.length === 0) return nextNodes;

        const compactedNodes = compactGraphAfterNodeRemoval(currentNodes, edges, removedNodeIds);
        const currentPositions = new Map(
          currentNodes.map((node) => [String(node.id), node.position]),
        );
        const compactedPositions = new Map(
          compactedNodes
            .filter((node) => {
              const currentPosition = currentPositions.get(String(node.id));
              return currentPosition
                && (currentPosition.x !== node.position.x || currentPosition.y !== node.position.y);
            })
            .map((node) => [String(node.id), node.position]),
        );
        return nextNodes.map((node) => {
          const position = compactedPositions.get(String(node.id));
          return position ? { ...node, position } : node;
        });
      });
      for (const change of changes) {
        if (change.type === 'position' && change.position && !change.dragging && positionChanged(change)) {
          pushHistorySnapshot(undefined, { coalesceKey: 'keyboard-position' });
          markLocalWrite(800);
          const moved = nodes.find((node) => node.id === change.id);
          if (moved) void updateNodePositionInBackend({ ...moved, position: change.position }).catch(reportPersistenceError);
        }
      }

      const selectedNodeId = selectedNodeIdRef.current;
      if (selectedNodeId && removedNodeIds.includes(selectedNodeId)) {
        selectedNodeIdRef.current = null;
        onNodeSelect(null, { openInspector: false });
      }
    },
    [edges, nodes, onNodeSelect, markLocalWrite, onCanvasEdited, pushHistorySnapshot]
  );

  const onEdgesChange = useCallback(
    (changes: EdgeChange[]) => {
      if (changes.some((change) => change.type !== 'select')) {
        onCanvasEdited?.();
      }
      const removedEdgeIds = changes
        .filter((c) => c.type === "remove")
        .map((c) => c.id);
      if (removedEdgeIds.length > 0) {
        pushHistorySnapshot();
        const removedEdges = edges.filter((edge) => removedEdgeIds.includes(edge.id));
        setEdges((currentEdges) => applyEdgeChanges(changes, currentEdges));
        markLocalWrite(5000);
        void Promise.all(
          removedEdges.map(async (edge) => {
            const sourceNode = nodes.find((n) => n.id === edge.source);
            const targetNode = nodes.find((n) => n.id === edge.target);
            if (!sourceNode || !targetNode) {
              throw new Error(`Could not resolve the endpoints for connection ${edge.id}.`);
            }
            await deleteEdgeFromBackend(sourceNode, targetNode, edge);
            onRemoveEdge?.(edge.id);
          }),
        ).then(() => {
          markLocalWrite(1000);
        }).catch(async (error) => {
          console.error("[FlowCanvas.tsx] Connection deletion failed:", error);
          toast.error("Could not remove connection", {
            description: error instanceof Error ? error.message : "The backend did not accept the deletion.",
          });
          try {
            await fetchGraphAndApply();
          } catch (syncError) {
            scheduleSyncRetry("Connection deletion recovery failed", syncError);
          }
        });
        return;
      }
      setEdges((eds) => applyEdgeChanges(changes, eds));
    },
    [
      edges,
      fetchGraphAndApply,
      markLocalWrite,
      nodes,
      onCanvasEdited,
      onRemoveEdge,
      pushHistorySnapshot,
      scheduleSyncRetry,
    ]
  );

  const onConnect = useCallback(
    async (params: Connection) => {
      if (!params.source || !params.target) return;

      if (params.source === params.target) {
        toast("Cannot connect a node to itself", { description: "Please connect to a different node" });
        return;
      }

      if (!params.sourceHandle || !params.targetHandle) {
        toast.error("Select explicit ports", {
          description: "Connections must link an output port to an input port.",
        });
        return;
      }

      const sourceNode = nodes.find((node) => node.id === params.source);
      const targetNode = nodes.find((node) => node.id === params.target);
      const sourcePort = sourceNode
        ? normalizeNodePorts(sourceNode.data?.ports, normalizeType(sourceNode.data?.type)).outputs
          .find((port) => port.id === params.sourceHandle)
        : undefined;
      const targetPort = targetNode
        ? normalizeNodePorts(targetNode.data?.ports, normalizeType(targetNode.data?.type)).inputs
          .find((port) => port.id === params.targetHandle)
        : undefined;
      if (!sourcePort || !targetPort) {
        toast.error("Invalid port connection", {
          description: "The selected source or target port no longer exists.",
        });
        return;
      }
      // Gradual typing: the connection is kept and validation reports it, so
      // an author can wire first and fix contracts (or regenerate) afterwards.
      const sourceKind = normalizeType(sourceNode?.data?.type);
      const sourceOutputs = normalizeNodePorts(sourceNode?.data?.ports, sourceKind).outputs;
      const portIssue = checkConnection(
        effectivePortType(
          sourcePort.type,
          inferOutputTypes(sourceKind, (sourceNode?.data || {}) as Record<string, unknown>,
            sourceOutputs.map((port) => port.id))[sourcePort.id],
        ),
        targetPort.type,
      );
      if (portIssue) {
        (portIssue.severity === "error" ? toast.error : toast.warning)(
          portIssue.severity === "error" ? "Incompatible port types" : "Check this connection",
          { description: portIssue.message },
        );
      }

      const duplicate = edges.some((edge) =>
        edge.source === params.source &&
        edge.target === params.target &&
        (edge.sourceHandle ?? null) === (params.sourceHandle ?? null) &&
        (edge.targetHandle ?? null) === (params.targetHandle ?? null)
      );
      if (duplicate) {
        toast("Connection already exists", { description: "This connection is already in place" });
        return;
      }
      pushHistorySnapshot();
      setEdges((eds) => addEdge(params, eds));
      onCanvasEdited?.();

      if (!sourceNode || !targetNode) {
        console.warn("[FlowCanvas.tsx] Could not find source/target nodes for edge creation.");
        return;
      }
      markLocalWrite(800);
      try { await addEdgeToBackend(sourceNode, targetNode, params); } catch (error) { reportPersistenceError(error); }
    },
    [edges, nodes, markLocalWrite, onCanvasEdited, pushHistorySnapshot]
  );

  connectStepsRef.current = async (sourceId, targetId) => {
    const source = nodes.find((node) => node.id === sourceId);
    const target = nodes.find((node) => node.id === targetId);
    if (!source || !target) return false;
    const output = normalizeNodePorts(source.data?.ports, normalizeType(source.data?.type)).outputs[0];
    const input = normalizeNodePorts(target.data?.ports, normalizeType(target.data?.type)).inputs[0];
    if (!output || !input) return false;
    await onConnect({ source: sourceId, target: targetId, sourceHandle: output.id, targetHandle: input.id });
    return true;
  };

  const onNodeClick = useCallback((_: React.MouseEvent, node: Node) => {
    selectedNodeIdRef.current = node.id;
    onNodeSelect(node);
  }, [onNodeSelect]);

  const openValidationIssue = useCallback((issue: ValidationIssue) => {
    const edge = issue.edgeId
      ? edges.find((candidate) => String(candidate.id || "") === issue.edgeId)
      : undefined;
    const nodeId = issue.nodeId || edge?.target || edge?.source;
    const node = displayedNodes.find((candidate) => String(candidate.id) === String(nodeId || ""));
    if (node) {
      selectedNodeIdRef.current = node.id;
      onNodeSelect(node);
      window.setTimeout(() => {
        const section = ["unknown-edge-port", "missing-edge-port"].includes(issue.code)
          ? "ports"
          : issue.category;
        document.getElementById(`inspector-${section}`)?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        });
      }, 150);
    }
    setIsValidationOpen(false);
  }, [displayedNodes, edges, onNodeSelect]);

  const onPaneClick = useCallback(() => {
    selectedNodeIdRef.current = null;
    onNodeSelect(null);
  }, [onNodeSelect]);

  const contextMenu = useCanvasContextMenu(reactFlowWrapper);

  const onDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  }, []);

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();

      const reactFlowBounds = reactFlowWrapper.current?.getBoundingClientRect();
      const nodeData = JSON.parse(event.dataTransfer.getData('application/reactflow'));

      if (!reactFlowBounds || !reactFlowInstance) return;

      const position = reactFlowInstance.project({
        x: event.clientX - reactFlowBounds.left,
        y: event.clientY - reactFlowBounds.top,
      });

      insertLibraryNode(nodeData, position);
    },
    [reactFlowInstance, insertLibraryNode]
  );

  const openSaveVersionDialog = async () => {
    try {
      const versions = await fetchPipelineVersions();
      const savedVersionCount = versions.filter((version) => !version.is_main).length;
      setVersionName(`Version ${savedVersionCount + 1}`);
    } catch {
      setVersionName(`Version ${new Date().toISOString().slice(0, 19).replace("T", " ")}`);
    }
    setIsSaveVersionOpen(true);
  };

  const saveFlow = async () => {
    try {
      if (!reactFlowInstance) return;
      const trimmedName = versionName.trim();
      if (!trimmedName) {
        toast.error("Version name is required");
        return;
      }
      setIsSavingVersion(true);
      const flow = createSerializableFlow();
      const savedVersion = await savePipelineVersion(trimmedName, flow);
      workspaceStorage.setItem('ai-flow', JSON.stringify(flow));
      markLocalWrite(1200);
      setIsSaveVersionOpen(false);
      onVersionSaved?.(savedVersion);
      toast.success('Version saved', {
        description: savedVersion.name,
      });
    } catch (error) {
      console.error('Error saving flow:', error);
      toast.error('Failed to save flow', {
        description: 'There was an error saving your pipeline',
      });
    } finally {
      setIsSavingVersion(false);
    }
  };

  const exportFlow = () => {
    try {
      if (reactFlowInstance) {
        const project = createProjectDocument(normalizeGraph(createSerializableFlow()));
        downloadJsonFile(project, 'inlumen-project.json');

        toast.success('Project JSON exported', {
          description: designValidation.valid
            ? 'The canonical Pipeline IR is valid.'
            : `Exported with ${designValidation.issues.length} validation issue${designValidation.issues.length === 1 ? '' : 's'}.`,
        });
      }
    } catch (error) {
      console.error('Error exporting flow:', error);
      toast.error('Failed to export flow', {
        description: 'There was an error exporting your pipeline',
      });
    }
  };

  const handleRunPipelineScriptGeneration = async () => {
    if (
      isGeneratingScripts
      || !generationPreflight
      || generationPreflight.target_count === 0
    ) return;
    const sampleDataAvailable = Boolean(
      generationPreflight.sample_data?.has_sample_data,
    );
    const mode = scriptGenerationMode === "validated" && !sampleDataAvailable
      ? "draft"
      : scriptGenerationMode;
    if (generationPreflight.protected_count > 0 && !overwriteProtectedCode) {
      toast.error("Replacement approval required", {
        description: "Confirm replacement of user-owned runtime code before generating.",
      });
      return;
    }
    if (validationErrors > 0) {
      toast.error("Resolve pipeline errors first", {
        description: `${validationErrors} design-time error${validationErrors === 1 ? "" : "s"} block safe code generation.`,
      });
      return;
    }
    const options = {
      ...modeToGenerationOptions(mode, sampleDataAvailable),
      scope: scriptGenerationScope,
      selectedFlowIds: scriptGenerationSelectedFlowIds,
      overwriteManualCode: overwriteProtectedCode,
      pipelineRequest: String(pipelinePrompt || "").trim(),
      userInstruction: scriptGenerationPrompt.trim(),
    };
    generationCancelRequestedRef.current = false;
    setIsGeneratingScripts(true);
    setIsStartingGeneration(true);
    setGenerationJob(null);
    try {
      const started = await startPipelineScriptGenerationRun(
        activeChatbotConfig,
        options,
      );
      if (!String(started.run_id || "").trim()) {
        throw new Error("Pipeline generation run did not return a run id.");
      }
      rememberGenerationJob(started);
      void loadRecentGenerationRuns();
      toast.info("Runtime generation started", {
        description: "This runs in the background. You can close this panel and return at any time.",
      });
    } catch (error) {
      if (generationCancelRequestedRef.current) {
        return;
      }
      console.error("[FlowCanvas.tsx] Generate pipeline scripts error:", error);
      toast.error("Script generation failed", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
      setIsGeneratingScripts(false);
    } finally {
      setIsStartingGeneration(false);
    }
  };

  const handleRepairFailedPipelineNode = async () => {
    if (isGeneratingScripts) return;
    const currentRunId = String(generationJob?.run_id || "").trim();
    const failedStep = failedGenerationStep(generationJob);
    const failedFlowId = String(failedStep?.flow_id || "").trim();
    if (!currentRunId || !failedFlowId) {
      toast.error("Repair unavailable", {
        description: "No failed node was found for this generation run.",
      });
      return;
    }
    setIsGeneratingScripts(true);
    generationCancelRequestedRef.current = false;
    try {
      const started = await resumePipelineScriptGenerationRun(
        currentRunId,
        activeChatbotConfig,
        {
          flowId: failedFlowId,
          repairAttempts: 4,
        },
      );
      rememberGenerationJob(started);
      void loadRecentGenerationRuns();
      toast.info("Node repair started", {
        description: "The repair is running in the background.",
      });
    } catch (error) {
      if (generationCancelRequestedRef.current) {
        return;
      }
      console.error("[FlowCanvas.tsx] Repair pipeline script error:", error);
      toast.error("Node repair failed", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
      setIsGeneratingScripts(false);
    }
  };

  const handleCancelPipelineScriptGeneration = async () => {
    if (!isGeneratingScripts) {
      setIsScriptGenerationOpen(false);
      return;
    }
    const runId = String(
      generationJob?.run_id || generationJob?.generation_run?.run_id || "",
    ).trim();
    if (!runId || isCancellingScripts) return;

    generationCancelRequestedRef.current = true;
    setIsCancellingScripts(true);
    try {
      const cancelled = await cancelPipelineScriptGenerationRun(runId);
      rememberGenerationJob(cancelled);
      toast.info("Runtime script generation stopped", {
        description: `Run ${runId.slice(0, 8)} was cancelled.`,
      });
    } catch (error) {
      generationCancelRequestedRef.current = false;
      toast.error("Could not stop generation", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    } finally {
      setIsCancellingScripts(false);
    }
  };

  const handleViewGenerationRun = async (run: PipelineGenerationJob) => {
    const runId = generationRunId(run);
    if (!runId) return;
    try {
      const loaded = await fetchPipelineScriptGenerationRun(runId);
      rememberGenerationJob(loaded);
      setIsScriptGenerationOpen(true);
    } catch (error) {
      toast.error("Could not open generation run", {
        description: error instanceof Error ? error.message : "Unknown error",
      });
    }
  };

  const handleViewGeneratedCode = () => {
    const persistedResult = generationJob?.persistence?.result as
      | {
        nodes?: Array<{ flow_id?: string }>;
        attached_flow_ids?: string[];
      }
      | undefined;
    const targetFlowIds = Array.from(new Set([
      ...(generationJob?.target_flow_ids || []),
      ...(generationJob?.preflight?.target_flow_ids || []),
      ...(persistedResult?.attached_flow_ids || []),
      ...(persistedResult?.nodes || []).map((node) => node.flow_id || ""),
      ...(generationJob?.generation_run?.steps || []).map((step) => step.flow_id || ""),
    ].map((flowId) => String(flowId).trim()).filter(Boolean)));
    const taskTarget = targetFlowIds.find((flowId) => {
      const node = displayedNodesRef.current.find(
        (candidate) => String(candidate.id) === String(flowId),
      );
      return node && normalizeType(node.data?.type) === "task";
    });
    const flowId = String(taskTarget || targetFlowIds[0] || "").trim();
    if (!flowId) return;
    const node = displayedNodesRef.current.find(
      (candidate) => String(candidate.id) === flowId,
    );
    if (!node) return;
    selectedNodeIdRef.current = node.id;
    onNodeSelect(node, { openInspector: true });
    setIsScriptGenerationOpen(false);
  };

  const reportImportError = (error: unknown) => {
    console.error('Error importing flow:', error);
    toast.error('Failed to import flow', {
      description: error instanceof Error && error.message
        ? error.message
        : 'There was an error importing your pipeline',
    });
  };

  // Puts an imported design on the canvas. ``artifact`` is set when the
  // backend built it from a bundle, an Argo workflow or a ZIP of code.
  const applyImportedDesign = async (
    flowData: unknown,
    artifact: ArtifactDesign | null,
    // Runs once the design is saved; returns notes on what it attached.
    afterSave?: () => Promise<string[]>,
  ) => {
    const normalizedImport = projectDocumentToGraph(flowData);
    const declaredNodes = withSecretsToEnter(normalizedImport.nodes, artifact?.secrets_to_enter);
    // Files named by the design that are not in this installation (a Project
    // JSON of another installation) are left out before anything changes.
    const missingFiles = await findMissingFiles(declaredNodes);
    const importedNodes = withoutMissingFiles(declaredNodes, missingFiles);
    const leftOut = missingFilesMessage(missingFiles);
    const importedEdges = normalizedImport.edges;
    const replacedSteps = nodes.length;
    const replaced = replacedSteps > 0
      ? ` It replaced ${replacedSteps} step${replacedSteps === 1 ? '' : 's'}.`
      : '';
    // Pending edits still belong to the active version: they are saved first,
    // and the import stops (nothing changed) when that fails. When a saved
    // version was open, this also returns how to undo the import truthfully.
    const restoreBeforeImport = (await onBeforeImport?.()) || null;
    pushHistorySnapshot();
    const importUndoDepth = undoStackRef.current.length;
    // The import replaces the canvas at once; the toast offers the way back.
    const undoImport = replacedSteps > 0 || restoreBeforeImport
      ? {
        label: 'Undo',
        onClick: () => {
          if (!restoreBeforeImport) {
            // Main was active: the history snapshot is Main's earlier content.
            void undoGraphChange();
            return;
          }
          // A saved version was open: Main gets back its earlier content and
          // that version is opened again. The import's history step is used up.
          if (undoStackRef.current.length === importUndoDepth) undoStackRef.current.pop();
          syncHistoryAvailability();
          void restoreBeforeImport().then(
            () => toast.success('Undo applied', { description: 'The version that was open before the import is open again, and Main has its earlier content.' }),
            (error: unknown) => toast.error('Undo failed', { description: error instanceof Error ? error.message : 'The state before the import could not be restored.' }),
          );
        },
      }
      : undefined;
    markLocalWrite(1200); // avoid immediate poll-refresh
    await rebuildBackendFromFlow(importedNodes, importedEdges);
    // The backend saves a whole graph as the working state and makes Main the
    // active version. The canvas follows before the next autosave, so the
    // import is never written into a saved version that was active.
    onActiveVersionChange?.(MAIN_PIPELINE_VERSION_UID);
    onCanvasEdited?.();
    setNodes(importedNodes);
    setEdges(importedEdges);
    nodeId = getNextNumericNodeId(importedNodes, 1);
    requestGraphViewportFit(); // show the whole imported design
    let attached = '';
    if (artifact && afterSave) {
      const attaching = toast.loading(artifact.kind === 'code-zip' ? 'Attaching the input files…' : 'Attaching the code and data of the bundle…');
      try {
        const notes = await afterSave();
        attached = notes[0] ? ` ${notes[0]}` : '';
        // For code the first note is the caution on the model's reading; keep it first.
        artifact = {
          ...artifact,
          notes: artifact.kind === 'code-zip' ? [...artifact.notes, ...notes] : [...notes, ...artifact.notes],
        };
        // The attachments changed the saved graph; show them on the canvas
        // and save the working state again, now with the attached files.
        await syncFromBackend();
        onCanvasEdited?.();
      } catch (error) {
        const reason = error instanceof Error ? error.message : 'unknown error';
        const failed = `The files were not attached (${reason}).`;
        artifact = {
          ...artifact,
          notes: artifact.kind === 'code-zip' ? [...artifact.notes, failed] : [failed, ...artifact.notes],
        };
      } finally {
        toast.dismiss(attaching);
      }
    }
    if (artifact) {
      const summary = artifact;
      toast.success(`Design imported from ${artifactKindLabel(artifact.kind)}`, {
        description: `${artifact.step_count} steps and ${artifact.connection_count} connections.`
          + (artifact.kind === 'code-zip' ? ' Inferred by the model: check each step.' : '') + attached
          + secretsToEnterMessage(artifact.secrets_to_enter) + leftOut + replaced,
        action: { label: 'Details', onClick: () => setImportSummary(summary) },
        cancel: undoImport,
        duration: 12000,
      });
    } else {
      toast.success('Project JSON imported', {
        description: 'The Pipeline IR was migrated and the design state was reconstructed.' + leftOut + replaced,
        cancel: undoImport,
        duration: undoImport ? 12000 : undefined,
      });
    }
  };

  const importFlow = async (e: React.ChangeEvent<HTMLInputElement>) => {
    try {
      const file = e.target.files?.[0];
      if (!file) return;
      // A bundle ZIP, a bundle manifest, an Argo workflow or a ZIP of code is
      // turned into Project JSON by the backend; Project JSON is read here.
      let flowData: unknown = null;
      let fromBackend = isArtifactFile(file);
      if (!fromBackend) {
        flowData = JSON.parse(await file.text());
        fromBackend = isArtifactJson(flowData);
      }
      if (!fromBackend) {
        await applyImportedDesign(flowData, null);
        return;
      }
      const answer = await designFromArtifact(file);
      if (!needsModelConsent(answer)) {
        // A bundle ZIP also holds the Task code and the Source data of its design.
        const fromBundleZip = answer.kind === 'inlumen-bundle' && /\.zip$/i.test(file.name);
        await applyImportedDesign(
          answer.project,
          answer,
          fromBundleZip ? async () => (await attachBundleFiles(file)).notes : undefined,
        );
        return;
      }
      // A ZIP of code: the design is inferred by the model, so the user sees
      // which files would be sent and decides first (CodeImportConsentDialog).
      if (!activeChatbotConfig) {
        throw new Error('This ZIP holds code. Choose a model in Settings to build a design from it.');
      }
      setCodeImport({ file, request: answer });
    } catch (error) {
      reportImportError(error);
    } finally {
      if (e.target) e.target.value = '';
    }
  };

  const confirmCodeImport = async () => {
    if (!codeImport || !activeChatbotConfig) return;
    setCodeImportBusy(true);
    try {
      const design = await designFromArtifact(codeImport.file, {
        consent: true,
        llmConfig: buildLLMRequestConfig(activeChatbotConfig),
      });
      if (needsModelConsent(design)) throw new Error('The design was not built.');
      setCodeImport(null);
      // The input files that the design names are attached to their Sources.
      const codeZip = codeImport.file;
      const sourceFiles = design.source_files ?? [];
      await applyImportedDesign(
        design.project,
        design,
        sourceFiles.length > 0 ? () => attachSourceFiles(codeZip, sourceFiles) : undefined,
      );
    } catch (error) {
      setCodeImport(null);
      reportImportError(error);
    } finally {
      setCodeImportBusy(false);
    }
  };

  const clearCanvas = async () => {
    try {
      await clearPipelineScriptGenerationRuns();
      resetGenerationHistoryState();
      pushHistorySnapshot();
      onCanvasEdited?.();
      setNodes([]);
      setEdges([]);
      selectedNodeIdRef.current = null;
      onNodeSelect(null);
      workspaceStorage.removeItem('ai-flow');
      workspaceStorage.removeItem('ai-flow-nodes');
      workspaceStorage.removeItem('ai-flow-edges');
      nodeId = 1;
      markLocalWrite(1200);
      await rebuildBackendFromFlow([], []);
      toast.success('Canvas cleared', {
        description: 'Nodes, edges, and generation history have been removed',
      });
    } catch (error) {
      console.error('[FlowCanvas.tsx] Canvas cleanup failed:', error);
      toast.error('Could not clear canvas', {
        description: error instanceof Error ? error.message : 'Workspace cleanup failed.',
      });
    }
  };

  const generationSteps = generationJob?.generation_run?.steps || [];
  const generationProgress = generationProgressPercent(generationJob);
  const generationStage = generationCurrentStage(generationJob);
  const generationStatus = effectiveGenerationStatus(generationJob);
  const generationElapsed = generationElapsedMs(generationJob, generationClockMs);
  const generationLive = generationLiveProgress(generationJob);
  const generationProgressUpdatedAt = generationJob?.generation_run?.progress_updated_at;
  const generationProgressUpdatedAtMs = generationProgressUpdatedAt
    ? Date.parse(generationProgressUpdatedAt)
    : Number.NaN;
  const generationProgressAgeMs = Number.isFinite(generationProgressUpdatedAtMs)
    ? Math.max(0, generationClockMs - generationProgressUpdatedAtMs)
    : null;
  const generationUsage = generationJob?.generation_run?.generation_usage;
  const generationFailed = ["invalid", "failed"].includes(generationStatus);
  const repairableFailedStep = failedGenerationStep(generationJob);
  const canRepairFailedNode = Boolean(
    generationJob &&
      generationFailed &&
      repairableFailedStep?.flow_id &&
      generationJob.result,
  );
  const generationPersistenceResult = generationJob?.persistence?.result as
    | {
      nodes?: Array<{ flow_id?: string }>;
      attached_flow_ids?: string[];
      reused_flow_ids?: string[];
    }
    | undefined;
  const attachedGenerationCount = Array.isArray(
    generationPersistenceResult?.attached_flow_ids,
  )
    ? generationPersistenceResult.attached_flow_ids.length
    : Array.isArray(generationPersistenceResult?.nodes)
      ? generationPersistenceResult.nodes.length
      : 0;
  const reusedGenerationCount = Array.isArray(
    generationPersistenceResult?.reused_flow_ids,
  )
    ? generationPersistenceResult.reused_flow_ids.length
    : generationJob?.reusable_flow_ids?.length || 0;
  const generationCompleted = Boolean(
    generationJob && GENERATION_TERMINAL_STATUSES.has(generationStatus),
  );
  const generationSucceeded = Boolean(
    generationCompleted
    && generationStatus === "valid"
    && generationJob?.persistence?.status === "persisted",
  );
  const generationSampleDataAvailable = Boolean(
    generationPreflight?.sample_data?.has_sample_data
    ?? uploadedSampleDataAvailable,
  );
  const selectedGenerationLabel = scriptGenerationSelectedFlowIds.length === 1
    ? displayedNodes.find(
      (node) => String(node.id) === scriptGenerationSelectedFlowIds[0],
    )?.data?.label || `Node ${scriptGenerationSelectedFlowIds[0]}`
    : `${scriptGenerationSelectedFlowIds.length} selected nodes`;
  const codegenModelName = activeChatbotConfig?.codegenModel?.trim() || "";
  const canStartGeneration = Boolean(
    !isGeneratingScripts
    && generationPreflight
    && generationPreflight.target_count > 0
    && !isGenerationPreflightLoading
    && !generationPreflightError
    && validationErrors === 0
    && codegenModelName
    && (
      generationPreflight.protected_count === 0
      || overwriteProtectedCode
    )
    && (
      scriptGenerationMode !== "validated"
      || generationSampleDataAvailable
    )
  );

  return (
    <div ref={reactFlowWrapper} className="relative h-full w-full">
      <PortDisplayContext.Provider value={{
        advanced: showPortDetails,
        validationByNode: designValidation.byNode,
      }}>
      <ReactFlow
        nodes={displayedNodes}
        edges={displayedEdges}
        onNodesChange={onNodesChangeInternal}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onNodeClick={onNodeClick}
        onPaneClick={onPaneClick}
        onNodeContextMenu={contextMenu.onNodeContextMenu}
        onEdgeContextMenu={contextMenu.onEdgeContextMenu}
        onSelectionContextMenu={contextMenu.onSelectionContextMenu}
        // Delete and Backspace are handled by useCanvasContextMenu, only on the canvas.
        deleteKeyCode={null}
        onInit={setReactFlowInstance}
        onDrop={onDrop}
        onDragOver={onDragOver}
        onNodeDragStart={() => {
          dragStartSnapshotRef.current = createHistorySnapshot();
        }}
        onNodeDragStop={(_, node) => {
          const dragStartSnapshot = dragStartSnapshotRef.current;
          dragStartSnapshotRef.current = null;
          if (!dragStartSnapshot) return;
          const finalNodes = nodes.map((currentNode) => (
            currentNode.id === node.id
              ? { ...currentNode, position: node.position }
              : currentNode
          ));
          if (dragStartSnapshot.signature === graphHistorySignature(finalNodes, edges)) return;
          pushHistorySnapshot(dragStartSnapshot);
          onCanvasEdited?.();
          markLocalWrite(800);
          void updateNodePositionInBackend(node).catch(reportPersistenceError);
        }}
        nodeTypes={nodeTypes}
        defaultEdgeOptions={{
          type: 'smoothstep',
          markerEnd: {
            type: MarkerType.ArrowClosed,
            width: 12,
            height: 12,
            color: 'hsl(var(--muted-foreground))',
          },
        }}
        connectionLineType={ConnectionLineType.SmoothStep}
        minZoom={GRAPH_MIN_ZOOM}
        // React Flow fits the view once, when the first steps appear; on the
        // practice canvas that would move the view under the tour's pointer.
        fitView={!practicing}
        fitViewOptions={GRAPH_FIT_VIEW_OPTIONS}
        className={cn(
          "flow-canvas transition-colors duration-300",
          isLightMode ? "bg-stone-50" : "bg-[#0F1C0F]"
        )}
      >
        <Controls className="bg-card border border-border rounded-md p-1" />

        <MiniMap
          nodeColor={n => {
            switch (n.data.type) {
              case 'source': return '#3B82F6';
              case 'task': return '#F59E0B';
              case 'destination': return '#10B981';
              case 'flow': return '#A855F7';
              case 'subpipeline': return '#06B6D4';
              default: return '#6B7280';
            }
          }}
          maskColor="rgba(0, 0, 0, 0.1)"
          className="bg-card/70 border border-border rounded-md"
        />

        <CodeImportConsentDialog
          request={codeImport?.request ?? null}
          fileName={codeImport?.file.name ?? ''}
          modelName={[activeChatbotConfig?.provider, activeChatbotConfig?.model].filter(Boolean).join(' / ')}
          busy={codeImportBusy}
          replacedSteps={nodes.length}
          onConfirm={confirmCodeImport}
          onCancel={() => setCodeImport(null)}
        />
        <ImportSummaryDialog design={importSummary} onClose={() => setImportSummary(null)} />
        <FlowCanvasActionsPanel
          fileInputRef={fileInputRef}
          onSave={openSaveVersionDialog}
          saveStatus={<GraphSaveStatus
            onDownload={() => {
              const draft = createSerializableFlow();
              downloadJsonFile(draft, 'inlumen-draft.json');
              downloadedDraftSignatureRef.current = graphHistorySignature(nodes, edges);
            }}
            onRetry={async () => {
              clearPersistenceError();
              await rebuildBackendFromFlow(nodes, edges, graphSettingsRef.current);
              onCanvasEdited?.();
            }}
            onReload={async () => {
              const epoch = persistenceEpoch();
              const draft = JSON.stringify(createSerializableFlow());
              workspaceStorage.setItem('ai-flow-recovery-draft', draft);
              const retainedLocally = workspaceStorage.getItem('ai-flow-recovery-draft') === draft;
              if (!retainedLocally && downloadedDraftSignatureRef.current !== graphHistorySignature(nodes, edges)) {
                throw new Error('Could not keep a local copy. Download your draft before reloading.');
              }
              await fetchGraphAndApply(true);
              // Keep queued autosaves blocked until React exposes the loaded graph.
              await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
              if (epoch !== persistenceEpoch()) return;
              releaseDraftProtection();
              clearPersistenceError();
            }}
          />}
          onUndo={() => { void undoGraphChange(); }}
          onRedo={() => { void redoGraphChange(); }}
          onExportJson={exportFlow}
          onImportClick={triggerImport}
          onImport={importFlow}
          showPortDetails={showPortDetails}
          onTogglePortDetails={() => setShowPortDetails((current) => !current)}
          validationErrors={validationErrors}
          validationWarnings={validationWarnings}
          onValidationClick={() => setIsValidationOpen(true)}
          onClear={clearCanvas}
          canUndo={historyAvailability.canUndo}
          canRedo={historyAvailability.canRedo}
          isHistoryRestoring={isHistoryRestoring}
          previewGraphChanges={previewGraphChanges}
          onPreviewGraphChangesChange={onPreviewGraphChangesChange}
        />
      </ReactFlow>
      <CanvasContextMenu {...contextMenu.menuProps} />
      </PortDisplayContext.Provider>

      <input
        ref={taskPackageInputRef}
        type="file"
        accept=".zip,application/zip"
        className="hidden"
        onChange={importTaskPackages}
      />

      <Dialog open={isTaskPackageGuideOpen} onOpenChange={setIsTaskPackageGuideOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Upload code ZIP</DialogTitle>
            <DialogDescription>
              Upload code you created outside inLUMEN.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 text-sm">
            <p className="leading-relaxed text-muted-foreground">
              Create one folder for each <span className="font-medium text-foreground">Task</span> in your pipeline.
              Folders include the Task name and a stable ID so they match automatically, even when names repeat. IDs are not step numbers: connections determine execution, including parallel branches.
            </p>
            <div className="rounded-lg border border-border bg-muted/30 p-3">
              <p className="mb-2 text-xs font-medium text-foreground">Example ZIP structure</p>
              <pre className="overflow-x-auto whitespace-pre text-xs leading-5 text-muted-foreground">{taskPackageExample}</pre>
            </div>
            <TaskPackageHelp />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setIsTaskPackageGuideOpen(false)}>Cancel</Button>
            <Button onClick={triggerTaskPackageImport}>Choose ZIP</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={taskPackageReview !== null}
        onOpenChange={(open) => { if (!open && !isTaskPackageImporting && !isTaskPackageValidating) setTaskPackageReview(null); }}
      >
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Review code ZIP</DialogTitle>
            <DialogDescription>
              Review task matches and fix any issues before importing. Validation does not execute code.
            </DialogDescription>
            <p className="break-all text-xs text-muted-foreground">{taskPackageReview?.archive.name}</p>
          </DialogHeader>
          <p role="status" className="text-sm text-muted-foreground">
            {isTaskPackageValidating ? 'Checking ZIP…' : taskPackageReview?.report.valid
              ? `${taskPackageReview.report.packages.length} Task packages ready to import`
              : `${taskPackageReview?.report.errors.length || 0} issues to resolve. Fix the ZIP, then choose the replacement.`}
          </p>
          <div className="max-h-[50vh] space-y-4 overflow-y-auto pr-1">
            {taskPackageReview?.report.packages.map(pkg => {
              const target = nodes.find(node => node.id === pkg.node_id);
              const connections = pkg.node_id ? taskConnections(pkg.node_id, nodes, edges) : null;
              return <div key={pkg.folder} className="rounded border p-3 space-y-2">
              <p className="font-medium">{target ? taskDisplayName(target, nodes) : 'Unmatched Task'}</p>
              <p className="break-all text-xs text-muted-foreground">{pkg.folder}</p>
              <select aria-label={`Target Task for ${pkg.folder}`} className="w-full rounded border bg-background p-2" value={pkg.node_id || ''} disabled={isTaskPackageImporting || isTaskPackageValidating}
                onChange={event => void mapTaskPackage(pkg.folder,event.target.value)}>
                <option value="">Choose Task</option>
                {nodes.filter(n => normalizeType(n.data?.type) === 'task').map(n => <option key={n.id} value={n.id}>{taskDisplayName(n, nodes)}</option>)}
              </select>
              {connections && <div className="text-xs text-muted-foreground">
                <p>Receives from: {connections.incoming.join(', ') || 'No incoming connections'}</p>
                <p>Sends to: {connections.outgoing.join(', ') || 'No outgoing connections'}</p>
              </div>}
              <p className="text-xs text-muted-foreground">{pkg.files.join(', ')}</p>
              {pkg.replaces_code && <p className="text-xs text-amber-600">Replaces the complete attached package, including dependencies and helper files.</p>}
              {pkg.errors.map((e,i) => <div key={i} role="alert" className="wrap-break-word text-xs text-destructive"><p>{e.message}</p>{e.hint && <p className="mt-1 text-foreground">{e.hint}</p>}</div>)}
              {pkg.warnings.map((warning,i) => <p key={i} className="text-xs text-muted-foreground">{warning}</p>)}
              {!pkg.errors.length && <p className="text-xs text-emerald-600">Package validated; execution not tested.</p>}
            </div>; })}
            {taskPackageReview && pipelinePackageIssues(taskPackageReview.report).map((error, index) => <p key={index} role="alert" className="text-sm text-destructive">{error.message}</p>)}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={triggerTaskPackageImport} disabled={isTaskPackageImporting || isTaskPackageValidating}>Choose replacement ZIP</Button>
            <Button size="sm" variant="outline" onClick={() => void recheckTaskPackages()} disabled={isTaskPackageImporting || isTaskPackageValidating}>Revalidate</Button>
            {!taskPackageReview?.report.valid && <Button size="sm" variant="outline" onClick={() => void copyTaskPackageRepairPrompt()} disabled={isTaskPackageImporting || isTaskPackageValidating}>Copy repair prompt</Button>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setTaskPackageReview(null)} disabled={isTaskPackageImporting || isTaskPackageValidating}>Cancel</Button>
            <Button onClick={() => void confirmTaskPackageImport()} disabled={isTaskPackageImporting || isTaskPackageValidating || !taskPackageReview?.report.valid}>
              {isTaskPackageImporting ? 'Importing…' : isTaskPackageValidating ? 'Checking…' : `Import ${taskPackageReview?.report.packages.length || 0} Task packages`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={isValidationOpen} onOpenChange={setIsValidationOpen}>
        <DialogContent className="max-h-[80vh] overflow-y-auto sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Pipeline validation</DialogTitle>
            <DialogDescription>
              {designValidation.issues.length === 0
                ? "The graph structure is valid. Task packages and execution are checked separately."
                : `${validationErrors} error${validationErrors === 1 ? "" : "s"} and ${validationWarnings} warning${validationWarnings === 1 ? "" : "s"} need attention.`}
            </DialogDescription>
          </DialogHeader>
          {designValidation.issues.length === 0 ? (
            <div className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm text-emerald-600">
              <CheckCircle2 className="h-4 w-4" />
              No validation issues found.
            </div>
          ) : (
            <div className="space-y-2">
              {designValidation.issues.map((issue, index) => {
                const subject = getValidationIssueSubject(issue, displayedNodes, edges);
                return (
                  <button
                    key={`${issue.code}-${issue.nodeId || issue.edgeId || index}`}
                    type="button"
                    onClick={() => openValidationIssue(issue)}
                    aria-label={`${subject.label}: ${issue.message}`}
                    className={cn(
                      "flex w-full items-start gap-2 rounded-lg border p-3 text-left text-sm transition-colors hover:bg-muted/60",
                      issue.severity === "error"
                        ? "border-red-500/30 bg-red-500/5"
                        : "border-amber-500/30 bg-amber-500/5",
                    )}
                  >
                    <AlertCircle className={cn(
                      "mt-0.5 h-4 w-4 shrink-0",
                      issue.severity === "error" ? "text-red-500" : "text-amber-500",
                    )} />
                    <span className="min-w-0">
                      <span className="block truncate font-semibold text-foreground">{subject.label}</span>
                      <span className="block text-xs font-medium capitalize text-muted-foreground">
                        {subject.context} · {issue.severity} · {issue.category}
                      </span>
                      <span className="mt-1 block text-muted-foreground">{issue.message}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog
        open={isScriptGenerationOpen}
        onOpenChange={setIsScriptGenerationOpen}
      >
        <DialogContent className="flex max-h-[90vh] flex-col overflow-hidden p-0 sm:max-w-2xl">
          <DialogHeader className="px-6 pt-6">
            <DialogTitle>
              {!generationJob
                ? "Generate runtime code"
                : isGeneratingScripts
                  ? "Generating runtime code"
                  : generationSucceeded
                    ? "Runtime code attached"
                    : generationStatus === "cancelled"
                      ? "Generation stopped"
                      : "Generation needs attention"}
            </DialogTitle>
            <DialogDescription>
              {!generationJob
                ? "Choose the scope and validation level. inLUMEN validates generated packages before attaching them."
                : isGeneratingScripts
                  ? "The run continues in the background when this panel is closed."
                  : generationSucceeded
                    ? "Validated packages were attached automatically to the selected scope."
                    : "No invalid candidate packages were attached."}
            </DialogDescription>
          </DialogHeader>

          <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
            {!generationJob ? (
              <div className="space-y-5">
                {isGenerationPreflightLoading && !generationPreflight ? (
                  <div className="flex items-center gap-2 rounded-md border border-border p-4 text-sm text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Inspecting runtime packages and Source input files…
                  </div>
                ) : generationPreflightError ? (
                  <div role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
                    {generationPreflightError}
                  </div>
                ) : generationPreflight && (
                  <div className="grid grid-cols-2 gap-2 text-sm">
                    <div className="rounded-md border border-border bg-muted/20 p-3">
                      <p className="text-xs text-muted-foreground">Packages to attach</p>
                      <p className="mt-1 font-semibold">{generationPreflight.target_count}</p>
                      <p className="text-xs text-muted-foreground">
                        {(generationPreflight.candidate_count || 0) > generationPreflight.target_count
                          ? `${generationPreflight.candidate_count} candidates generated for pipeline validation`
                          : `${generationPreflight.reused_count} validated package${generationPreflight.reused_count === 1 ? "" : "s"} reused`}
                      </p>
                    </div>
                    <div className="rounded-md border border-border bg-muted/20 p-3">
                      <p className="text-xs text-muted-foreground">Code model</p>
                      <p className={cn("mt-1 truncate font-semibold", !codegenModelName && "text-destructive")}>
                        {codegenModelName || "Not configured"}
                      </p>
                      <p className="text-xs text-muted-foreground">{activeChatbotConfig?.provider || "Open Settings to configure"}</p>
                    </div>
                    <div className="rounded-md border border-border bg-muted/20 p-3">
                      <p className="text-xs text-muted-foreground">Source input files</p>
                      <p className="mt-1 font-semibold">
                        {generationPreflight.sample_data?.sample_file_count || 0} attached
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {generationSampleDataAvailable ? "Available for execution" : "Static validation only"}
                      </p>
                    </div>
                    <button
                      type="button"
                      className={cn(
                        "rounded-md border border-border bg-muted/20 p-3 text-left",
                        validationErrors > 0 && "border-destructive/40 bg-destructive/5",
                      )}
                      onClick={() => {
                        setIsScriptGenerationOpen(false);
                        setIsValidationOpen(true);
                      }}
                    >
                      <p className="text-xs text-muted-foreground">Pipeline design</p>
                      <p className="mt-1 font-semibold">
                        {validationErrors > 0
                          ? `${validationErrors} blocking error${validationErrors === 1 ? "" : "s"}`
                          : validationWarnings > 0
                            ? `${validationWarnings} warning${validationWarnings === 1 ? "" : "s"}`
                            : "Ready"}
                      </p>
                      <p className="text-xs text-muted-foreground">Open validation</p>
                    </button>
                  </div>
                )}

                <div className="space-y-2">
                  <Label>Scope</Label>
                  <RadioGroup
                    value={scriptGenerationScope}
                    onValueChange={(value) => {
                      generationPreflightRequestRef.current += 1;
                      setScriptGenerationScope(value as PipelineScriptGenerationScope);
                      setGenerationPreflight(null);
                      setIsGenerationPreflightLoading(true);
                      setGenerationPreflightError("");
                      setOverwriteProtectedCode(false);
                    }}
                    className="grid gap-2"
                  >
                    {[
                      {
                        value: "missing_changed",
                        title: "Missing or changed",
                        description: "Generate only packages that are absent, stale, or invalid. Reuse validated packages.",
                        disabled: false,
                      },
                      {
                        value: "selected",
                        title: scriptGenerationSelectedFlowIds.length > 0
                          ? `Selected: ${selectedGenerationLabel}`
                          : "Selected nodes",
                        description: "Attach only the node scope opened from the Inspector. A full plan may be generated for pipeline validation.",
                        disabled: scriptGenerationSelectedFlowIds.length === 0,
                      },
                      {
                        value: "all",
                        title: "Entire pipeline",
                        description: "Regenerate every runtime package from one coherent pipeline plan.",
                        disabled: false,
                      },
                    ].map((option) => (
                      <Label
                        key={option.value}
                        htmlFor={`script-scope-${option.value}`}
                        className={cn(
                          "flex cursor-pointer items-start gap-3 rounded-md border border-border p-3 transition-colors",
                          scriptGenerationScope === option.value && "border-primary bg-primary/10",
                          option.disabled && "cursor-not-allowed opacity-50",
                        )}
                      >
                        <RadioGroupItem
                          id={`script-scope-${option.value}`}
                          value={option.value}
                          disabled={option.disabled || isGenerationPreflightLoading}
                          className="mt-1"
                        />
                        <span className="grid gap-1">
                          <span className="font-medium">{option.title}</span>
                          <span className="text-sm font-normal text-muted-foreground">{option.description}</span>
                        </span>
                      </Label>
                    ))}
                  </RadioGroup>
                </div>

                <div className="grid gap-2">
                  <Label htmlFor="pipeline-runtime-prompt">Additional generation instructions <span className="font-normal text-muted-foreground">(optional)</span></Label>
                  <Textarea
                    id="pipeline-runtime-prompt"
                    value={scriptGenerationPrompt}
                    onChange={(event) => setScriptGenerationPrompt(event.target.value)}
                    placeholder="Add implementation constraints, preferred libraries, or performance requirements."
                    className="min-h-20"
                  />
                  {String(pipelinePrompt || "").trim() && (
                    <p className="text-xs text-muted-foreground">
                      The pipeline request from the chat is already sent to the code model.
                    </p>
                  )}
                </div>

                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-3">
                    <Label>Validation</Label>
                    <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      {generationSampleDataAvailable ? (
                        <><CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" /> Sample execution available</>
                      ) : (
                        <><AlertCircle className="h-3.5 w-3.5 text-amber-500" /> No Source input files</>
                      )}
                    </span>
                  </div>
                  <RadioGroup
                    value={scriptGenerationMode}
                    onValueChange={(value) => setScriptGenerationMode(value as PipelineScriptGenerationMode)}
                    className="grid gap-2"
                  >
                    {generationModeOptions.map((option) => {
                      const Icon = option.icon;
                      const disabled = option.value === "validated" && !generationSampleDataAvailable;
                      return (
                        <Label
                          key={option.value}
                          htmlFor={`script-generation-${option.value}`}
                          className={cn(
                            "flex cursor-pointer items-start gap-3 rounded-md border border-border p-3 transition-colors",
                            scriptGenerationMode === option.value && "border-primary bg-primary/10",
                            disabled && "cursor-not-allowed opacity-50",
                          )}
                        >
                          <RadioGroupItem
                            id={`script-generation-${option.value}`}
                            value={option.value}
                            disabled={disabled}
                            className="mt-1"
                          />
                          <Icon className="mt-0.5 h-4 w-4 shrink-0 text-primary-text" />
                          <span className="grid gap-1">
                            <span className="font-medium">{option.title}</span>
                            <span className="text-sm font-normal text-muted-foreground">{option.description}</span>
                          </span>
                        </Label>
                      );
                    })}
                  </RadioGroup>
                </div>

                {generationPreflight && generationPreflight.protected_count > 0 && (
                  <div className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
                    <p className="font-medium text-amber-600">
                      {generationPreflight.protected_count} package{generationPreflight.protected_count === 1 ? " contains" : "s contain"} user-owned code
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      inLUMEN will not replace uploaded or manually edited runtime code without explicit approval.
                    </p>
                    <label className="mt-3 flex items-start gap-2">
                      <input
                        type="checkbox"
                        checked={overwriteProtectedCode}
                        onChange={(event) => setOverwriteProtectedCode(event.target.checked)}
                        className="mt-0.5"
                      />
                      <span>I understand and want to replace the protected packages.</span>
                    </label>
                  </div>
                )}

                {generationPreflight?.target_count === 0 && !isGenerationPreflightLoading && (
                  <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm text-emerald-600">
                    All runtime packages in this scope are current and validated.
                  </div>
                )}

                <details className="rounded-md border border-border bg-muted/10 p-3 text-sm">
                  <summary className="cursor-pointer font-medium">What will be created and validated?</summary>
                  <div className="mt-3 space-y-2 text-xs text-muted-foreground">
                    <p>Each generated package contains <code className="text-foreground">main.py</code>, an optional <code className="text-foreground">requirements.txt</code>, <code className="text-foreground">node-manifest.json</code>, and a validation report.</p>
                    <p>Packages are attached only after the selected pipeline scope passes contract validation. Deployment Dockerfiles remain exporter-managed.</p>
                    {generationPreflight?.sample_data?.sample_nodes?.map((sampleNode) => (
                      <p key={sampleNode.flow_id}>
                        <span className="font-medium text-foreground">{sampleNode.label || sampleNode.flow_id}:</span>{" "}
                        {(sampleNode.files || []).map((file) => file.filename).filter(Boolean).join(", ")}
                      </p>
                    ))}
                  </div>
                </details>

                {recentGenerationRuns.length > 0 && (
                  <div className="space-y-2">
                    <Label>Recent runs</Label>
                    <div className="divide-y divide-border rounded-md border border-border">
                      {recentGenerationRuns.slice(0, 4).map((run) => (
                        <button
                          key={generationRunId(run)}
                          type="button"
                          onClick={() => { void handleViewGenerationRun(run); }}
                          className="flex w-full items-center justify-between gap-3 px-3 py-2 text-left text-sm hover:bg-muted/50"
                        >
                          <span className="min-w-0">
                            <span className="block truncate font-medium">
                              {run.target_flow_ids?.length || run.preflight?.target_count || "Pipeline"} package scope
                            </span>
                            <span className="block text-xs text-muted-foreground">
                              {run.created_at ? new Date(run.created_at).toLocaleString() : `Run ${generationRunId(run).slice(0, 8)}`}
                            </span>
                          </span>
                          <span className="shrink-0 text-xs text-muted-foreground">{generationStatusLabel(effectiveGenerationStatus(run))}
                            {run.duration_ms != null && <span className="block">{formatGenerationDuration(run.duration_ms)}</span>}
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-4">
                <div className={cn(
                  "rounded-lg border p-4",
                  generationSucceeded
                    ? "border-emerald-500/30 bg-emerald-500/10"
                    : generationFailed
                      ? "border-destructive/40 bg-destructive/10"
                      : "border-border bg-muted/20",
                )}>
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <p className="font-semibold">{generationStatusLabel(generationStatus)}</p>
                      <p className="text-xs text-muted-foreground">Run {generationRunId(generationJob).slice(0, 8)}</p>
                    </div>
                    <span className="rounded-full border border-border bg-background/70 px-2 py-1 text-xs capitalize">
                      {generationJob.generation_scope?.replace(/_/g, " ") || generationJob.mode || "pipeline"}
                    </span>
                  </div>
                  {isGeneratingScripts && (
                    <div className="mt-4 space-y-2">
                      <Progress value={generationProgress} />
                      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <span className="font-medium text-foreground">
                          {generationProgress}% · {generationStageLabel(generationStage)}
                        </span>
                        <span className="text-muted-foreground">
                          Elapsed {formatGenerationDuration(generationElapsed)}
                        </span>
                      </div>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <div className="flex items-start gap-2 rounded-md bg-background/60 p-2.5 text-xs">
                          <Clock3 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />
                          <div>
                            <p className="font-medium text-foreground">Current run progress</p>
                            {generationLive.totalSteps > 0 ? (
                              <p className="text-muted-foreground">
                                {generationLive.completedSteps} of {generationLive.totalSteps} packages complete
                                {generationLive.attempt > 1 ? ` · repair attempt ${generationLive.attempt}` : ''}
                              </p>
                            ) : (
                              <p className="text-muted-foreground">
                                Waiting for the first measurable worker milestone…
                              </p>
                            )}
                            <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground/80">
                              Live stages and completed packages only; no past-run ETA.
                            </p>
                          </div>
                        </div>
                        <div className="flex items-start gap-2 rounded-md bg-background/60 p-2.5 text-xs">
                          <Activity className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-500" />
                          <div>
                            <p className="font-medium text-foreground">Live activity</p>
                            <p className="text-muted-foreground">
                              {generationProgressAgeMs == null
                                ? "Waiting for the first worker update…"
                                : generationProgressAgeMs < 2_000
                                  ? "Updated just now"
                                  : `Updated ${formatGenerationDuration(generationProgressAgeMs)} ago`}
                              {generationJob.generation_run?.progress_revision
                                ? ` · event ${generationJob.generation_run.progress_revision}`
                                : ""}
                            </p>
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                  <div className="mt-4 grid grid-cols-2 gap-2 text-sm">
                    <div className="rounded-md bg-background/60 p-3">
                      <p className="text-xs text-muted-foreground">Generation cost</p>
                      <p className="font-semibold">{formatGenerationCost(generationUsage?.cost_usd)}</p>
                      <p className="text-xs text-muted-foreground">
                        {generationUsage?.request_count || 0} model request{generationUsage?.request_count === 1 ? "" : "s"}
                      </p>
                    </div>
                    <div className="rounded-md bg-background/60 p-3">
                      <p className="text-xs text-muted-foreground">Model tokens</p>
                      <p className="font-semibold">{formatGenerationTokens(generationUsage?.total_tokens)}</p>
                      <p className="text-xs text-muted-foreground">Provider-reported usage</p>
                    </div>
                  </div>
                  {generationCompleted && (
                    <div className="mt-4 grid grid-cols-2 gap-2 text-sm">
                      <div className="rounded-md bg-background/60 p-3">
                        <p className="text-xs text-muted-foreground">Generation duration</p>
                        <p className="font-semibold">{generationJob.duration_ms == null ? "Unavailable" : formatGenerationDuration(generationJob.duration_ms)}</p>
                        <p className="text-xs text-muted-foreground">{generationJob.timing_interrupted ? "Interrupted; completion time unknown" : "Worker time, including validation and repairs"}</p>
                      </div>
                      <div className="rounded-md bg-background/60 p-3">
                        <p className="text-xs text-muted-foreground">Queue time</p>
                        <p className="font-semibold">{generationJob.queue_duration_ms == null ? "Unavailable" : formatGenerationDuration(generationJob.queue_duration_ms)}</p>
                        <p className="text-xs text-muted-foreground">Before the worker starts; excluded from duration</p>
                      </div>
                    </div>
                  )}
                  {generationSucceeded && (
                    <div className="mt-4 grid grid-cols-2 gap-2 text-sm">
                      <div className="rounded-md bg-background/60 p-3">
                        <p className="text-xs text-muted-foreground">Attached</p>
                        <p className="font-semibold">{attachedGenerationCount} package{attachedGenerationCount === 1 ? "" : "s"}</p>
                      </div>
                      <div className="rounded-md bg-background/60 p-3">
                        <p className="text-xs text-muted-foreground">Reused</p>
                        <p className="font-semibold">{reusedGenerationCount} package{reusedGenerationCount === 1 ? "" : "s"}</p>
                      </div>
                    </div>
                  )}
                </div>

                {generationSteps.length > 0 && (
                  <div className="space-y-2">
                    <Label>{isGeneratingScripts ? "Progress" : "Node results"}</Label>
                    <div className="divide-y divide-border rounded-md border border-border">
                      {generationSteps.map((step) => {
                        const nodeLabel = displayedNodes.find((node) => String(node.id) === String(step.flow_id))?.data?.label;
                        return (
                          <div key={`${step.flow_id}-${step.stage}`} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                            <span className="min-w-0 truncate">
                              <span className="font-medium">{nodeLabel || `Node ${step.flow_id || "?"}`}</span>
                              <span className="ml-2 text-xs text-muted-foreground">{generationStageLabel(step.stage)}</span>
                            </span>
                            <span className={cn(
                              "shrink-0 text-xs",
                              step.status === "valid" ? "text-emerald-500" : step.status === "invalid" || step.status === "failed" ? "text-destructive" : "text-muted-foreground",
                            )}>
                              {generationStatusLabel(step.status || "running")}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {(generationFailed || (
                  generationCompleted
                  && !generationSucceeded
                  && generationStatus !== "cancelled"
                )) && (
                  <div role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
                    {generationFailureMessage(generationJob)}
                  </div>
                )}

                {isGeneratingScripts && (
                  <p className="text-sm text-muted-foreground">
                    You can close this panel and continue working. Use Generate code → View run to return.
                  </p>
                )}
              </div>
            )}
          </div>

          <DialogFooter className="border-t border-border px-6 pb-6 pt-4">
            {!generationJob ? (
              <>
                <Button variant="outline" onClick={() => setIsScriptGenerationOpen(false)}>Close</Button>
                <Button
                  onClick={() => { void handleRunPipelineScriptGeneration(); }}
                  disabled={!canStartGeneration}
                >
                  {(isGenerationPreflightLoading || isStartingGeneration) && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  {isStartingGeneration ? "Starting generation…" : "Generate and attach"}
                </Button>
              </>
            ) : isGeneratingScripts ? (
              <>
                <Button variant="outline" onClick={() => setIsScriptGenerationOpen(false)}>Close and continue</Button>
                <Button
                  variant="destructive"
                  onClick={() => { void handleCancelPipelineScriptGeneration(); }}
                  disabled={isCancellingScripts}
                >
                  {isCancellingScripts && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Stop generation
                </Button>
              </>
            ) : (
              <>
                <Button variant="outline" onClick={() => setIsScriptGenerationOpen(false)}>Close</Button>
                {canRepairFailedNode && (
                  <Button variant="outline" onClick={() => { void handleRepairFailedPipelineNode(); }}>
                    Retry {displayedNodes.find((node) => String(node.id) === String(repairableFailedStep?.flow_id))?.data?.label || `Node ${repairableFailedStep?.flow_id}`}
                  </Button>
                )}
                {generationSucceeded ? (
                  <Button onClick={handleViewGeneratedCode}>View generated code</Button>
                ) : generationStatus !== "cancelled" ? (
                  <Button onClick={() => {
                    const previousScope = generationJob.generation_scope || "missing_changed";
                    const selectedIds = previousScope === "selected" ? generationJob.target_flow_ids || [] : [];
                    generationPreflightRequestRef.current += 1;
                    setScriptGenerationScope(previousScope);
                    setScriptGenerationSelectedFlowIds(selectedIds);
                    setGenerationPreflight(null);
                    setIsGenerationPreflightLoading(true);
                    setGenerationPreflightError("");
                    setOverwriteProtectedCode(false);
                    setGenerationJob(null);
                  }}>
                    Adjust and retry
                  </Button>
                ) : null}
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={isSaveVersionOpen} onOpenChange={setIsSaveVersionOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Save Version</DialogTitle>
            <DialogDescription>
              Name this pipeline snapshot before saving it.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor="pipeline-version-name">Version name</Label>
            <Input
              id="pipeline-version-name"
              value={versionName}
              onChange={(event) => setVersionName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  void saveFlow();
                }
              }}
            />
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setIsSaveVersionOpen(false)}
              disabled={isSavingVersion}
            >
              Cancel
            </Button>
            <Button
              onClick={() => { void saveFlow(); }}
              disabled={isSavingVersion || !versionName.trim()}
            >
              {isSavingVersion ? "Saving..." : "Save Version"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
});

interface WrappedFlowCanvasProps extends FlowCanvasProps {
  flowCanvasRef?: React.RefObject<FlowCanvasRef>;
}

/** FlowCanvas inside its own ReactFlowProvider; the ref is passed as the flowCanvasRef prop. */
export const WrappedFlowCanvas = ({
  onNodeSelect,
  onNodesChange,
  onRemoveEdge,
  isLightMode,
  activeChatbotConfig,
  pipelinePrompt,
  onVersionSaved,
  onCanvasEdited,
  onBeforeImport,
  onActiveVersionChange,
  onActiveVersionNameChange,
  onPipelineDescriptionChange,
  onDisplayModeChange,
  followAssistantDrawing,
  workspaceResetKey,
  previewGraphChanges,
  onPreviewGraphChangesChange,
  flowCanvasRef,
}: WrappedFlowCanvasProps) => (
  <ReactFlowProvider>
    <FlowCanvas
      ref={flowCanvasRef}
      onNodeSelect={onNodeSelect}
      onNodesChange={onNodesChange}
      onRemoveEdge={onRemoveEdge}
      isLightMode={isLightMode}
      activeChatbotConfig={activeChatbotConfig}
      pipelinePrompt={pipelinePrompt}
      onVersionSaved={onVersionSaved}
      onCanvasEdited={onCanvasEdited}
      onBeforeImport={onBeforeImport}
      onActiveVersionChange={onActiveVersionChange}
      onActiveVersionNameChange={onActiveVersionNameChange}
      onPipelineDescriptionChange={onPipelineDescriptionChange}
      onDisplayModeChange={onDisplayModeChange}
      followAssistantDrawing={followAssistantDrawing}
      workspaceResetKey={workspaceResetKey}
      previewGraphChanges={previewGraphChanges}
      onPreviewGraphChangesChange={onPreviewGraphChangesChange}
    />
  </ReactFlowProvider>
);
