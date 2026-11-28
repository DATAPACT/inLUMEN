import { getWorkspaceStorage, type WorkspaceStorage } from '@/lib/workspaceStorage';
import React, { useState, useCallback, useEffect, useLayoutEffect, useRef, lazy, Suspense } from 'react';
import { apiFetch } from '@/lib/apiFetch';
import { INLUMEN_API_URL } from '@/config/api';
import { cn } from '@/lib/utils';
const Sidebar = lazy(() => import('@/components/Sidebar').then((module) => ({ default: module.Sidebar })));
import type { PropertyNodeData } from '@/components/properties/PropertiesPanel';
const PropertiesPanel = lazy(() => import('@/components/properties/PropertiesPanel').then((module) => ({ default: module.PropertiesPanel })));
import { Toolbar } from '@/components/Toolbar';
import { Tutorial, TutorialHelpEntry } from '@/features/tutorial/Tutorial';
import { useTutorial } from '@/features/tutorial/useTutorial';
import { WrappedFlowCanvas, FlowCanvasRef } from '@/components/flow/FlowCanvas';
import { ChatPanel } from '@/components/chat/ChatPanel';
const GraphChangePreviewDialog = lazy(() => import('@/components/chat/GraphChangePreviewDialog').then((module) => ({ default: module.GraphChangePreviewDialog })));
const VersionsPanel = lazy(() => import('@/components/versions/VersionsPanel').then((module) => ({ default: module.VersionsPanel })));
import { CanvasSyncStatus, ChatMessage } from '@/features/chat/chatTypes';
import { sanitizeAssistantMessage } from '@/features/chat/messageSafety';
import { useConversationSync } from '@/features/chat/useConversationSync';
import { clearConversation, updateProposal } from '@/features/chat/conversationService';
import { graphPreviewDefault, graphPreviewPreference } from '@/features/chat/graphPreviewPreference';
import { CHAT_PROMPT_SUGGESTIONS } from '@/features/chat/promptSuggestions';
import {
  MAIN_PIPELINE_VERSION_UID,
  applyPipelineGraphPreview,
  clearPipelineWorkspace,
  fetchProvenanceProvO,
  fetchProvenanceReport,
  restorePipelineVersion,
  savePipelineActiveVersion,
  setPipelineVersionAsMain,
  type PipelineVersionSummary,
  type PipelineVersionGraph,
} from '@/features/flow/flowPersistence';
import { getGraphRevision } from '@/features/flow/persistenceState';
import { hasGraphContentChanges, normalizeGraph } from '@/features/flow/flowGraph';
import { notifyReusablePipelineCatalogChanged } from '@/features/flow/subpipelinePersistence';
import { toast } from 'sonner';
import {
  Settings,
  PanelLeft,
  SlidersHorizontal,
  MessageSquare,
  RotateCcw,
  Sun,
  Moon,
  Keyboard,
  HelpCircle,
  Key,
  ChevronDown,
  Edit,
  PlusCircle,
  Trash2,
} from 'lucide-react';
import { ResizablePanelGroup, ResizablePanel, ResizableHandle } from '@/components/ui/resizable';
import type { ImperativePanelHandle } from 'react-resizable-panels';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Node } from 'reactflow';
import {
  ChatbotConfig,
  buildLLMRequestConfig,
  fetchChatbotConfigs,
  deleteChatbotConfig,
  formatProviderLabel,
  getDefaultChatbotConfig,
  readSelectedChatbotConfigId,
  writeSelectedChatbotConfigId
} from '@/features/chat/chatbotService';
import { ChatbotConfigForm } from '@/components/settings/ChatbotConfigForm';
import { ApplicationLLMSettings } from '@/components/settings/ApplicationLLMSettings';
import { useAuthSession } from '@/context/authSession';
import { canManageApplicationLLM } from '@/lib/applicationAdmin';

const CHAT_SESSION_KEY = "chat-session-id";
const CHAT_TRANSCRIPT_KEY = "inlumen-chat-transcript";
const CHAT_HISTORY_KEY = "inlumen-chat-history";
const PIPELINE_PROMPT_KEY = "inlumen-pipeline-high-level-prompt";
const PANEL_STATE_KEY = "inlumen-panel-preferences";
const THEME_KEY = "inlumen-theme";
const GRAPH_PREVIEW_KEY = "inlumen-preview-graph-changes";
const GRAPH_PREVIEW_DEFAULT_KEY = "inlumen-preview-graph-default";
const CHAT_PROCESSING_TOAST_ID = "pipeline-chat-processing";
const createChatTurnId = () => {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `turn-${Date.now()}-${Math.random().toString(36).slice(2)}`;
};
type RightPanel = 'inspector' | 'chat' | 'versions' | null;

type PanelPreferences = {
  libraryOpen: boolean;
  rightPanel: RightPanel;
};

type PendingGraphPreview = {
  messageId?: string;
  baseline: unknown;
  proposal: unknown;
  expectedRevision: string | null;
  versionUid: string;
  versionName: string;
  requestMessage: string;
  stale: boolean;
  conversationMessageIndex: number;
};

const DEFAULT_PANEL_PREFERENCES: PanelPreferences = {
  libraryOpen: false,
  rightPanel: null,
};

const readPanelPreferences = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()): PanelPreferences => {
  try {
    const saved = workspaceStorage.getItem(PANEL_STATE_KEY);
    if (!saved) return DEFAULT_PANEL_PREFERENCES;
    const parsed = JSON.parse(saved) as Partial<PanelPreferences>;
    const rightPanel =
      parsed.rightPanel === 'inspector' || parsed.rightPanel === 'chat' || parsed.rightPanel === 'versions'
        ? parsed.rightPanel
        : null;
    return {
      libraryOpen: typeof parsed.libraryOpen === 'boolean'
        ? parsed.libraryOpen
        : DEFAULT_PANEL_PREFERENCES.libraryOpen,
      rightPanel,
    };
  } catch {
    return DEFAULT_PANEL_PREFERENCES;
  }
};

const readSavedTheme = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return workspaceStorage.getItem(THEME_KEY) === "light";
  } catch {
    return false;
  }
};

const readGraphPreviewPreference = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return graphPreviewPreference(workspaceStorage.getItem(GRAPH_PREVIEW_KEY), workspaceStorage.getItem(GRAPH_PREVIEW_DEFAULT_KEY));
  } catch {
    return graphPreviewDefault();
  }
};

const createDownloadTimestamp = () =>
  new Date().toISOString().replace(/[:.]/g, "-");

const safeDownloadLabel = (value: string) =>
  value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "main";

const graphProposalStatusLabel = (status: ChatMessage['graphProposalStatus']) => {
  if (status === 'pending') return 'Draft proposal · awaiting review';
  if (status === 'applied') return 'Proposal applied to canvas';
  if (status === 'discarded') return 'Proposal discarded · canvas unchanged';
  return '';
};

const graphNodeCount = (graph: unknown) =>
  graph && typeof graph === "object" && Array.isArray((graph as { nodes?: unknown }).nodes)
    ? (graph as { nodes: unknown[] }).nodes.length
    : 0;

const downloadBlob = (blob: Blob, filename: string) => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
};

type FlowNodeData = PropertyNodeData;

type FlowNode = Node<FlowNodeData>;

type DragNodeType = {
  type: string;
  data: FlowNodeData;
};

type ChatApiResponse = {
  assistant_message_id?: string;
  user_message_id?: string;
  turn_id?: string;
  session_id?: string;
  status?: string;
  rollback_applied?: boolean;
  assistant_message?: string;
  graph?: unknown;
  sync?: {
    status?: string;
    guardrail_passed?: boolean;
    graph_safe_to_apply?: boolean;
    rollback_applied?: boolean;
    expected_graph_change?: boolean;
    graph_changed?: boolean;
    message?: string;
    node_count?: number;
    edge_count?: number;
    updated_at?: string | null;
    preview_pending?: boolean;
    validation_errors?: string[];
  };
};

const Index = () => {
  const [workspaceStorage] = useState(() => getWorkspaceStorage());
  const [selectedNode, setSelectedNode] = useState<FlowNode | null>(null);
  const [activeTab, setActiveTab] = useState('lab'); // 'lab', 'overview', or 'simulate'
  const [userInput, setUserInput] = useState('');
  const [isProcessing, setIsProcessing] = useState(false);
  const [flowNodes, setFlowNodes] = useState<FlowNode[]>([]);
  const serverChat = useConversationSync(isProcessing);
  const { messages: conversation, setMessages: setConversation, conversationId: chatSessionId, setConversationId: setChatSessionId, reset: resetServerChat } = serverChat;
  const [canvasSyncStatus, setCanvasSyncStatus] = useState<CanvasSyncStatus>({
    state: 'idle',
    message: 'Canvas is ready',
  });
  const [isLightMode, setIsLightMode] = useState(readSavedTheme);
  const [panelPreferences, setPanelPreferences] = useState<PanelPreferences>(readPanelPreferences);
  const [previewGraphChanges, setPreviewGraphChanges] = useState(readGraphPreviewPreference);
  const [pendingGraphPreview, setPendingGraphPreview] = useState<PendingGraphPreview | null>(null);
  const [isApplyingGraphPreview, setIsApplyingGraphPreview] = useState(false);
  const [isHelpOpen, setIsHelpOpen] = useState(false);
  const tutorial = useTutorial();
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [isSharedLLMSettingsOpen, setIsSharedLLMSettingsOpen] = useState(false);
  const { session, authEnabled } = useAuthSession();
  const canManageSharedLLM = canManageApplicationLLM(authEnabled, session);
  const flowCanvasRef = useRef<FlowCanvasRef>(null);
  const libraryPanelRef = useRef<ImperativePanelHandle>(null);
  const rightPanelRef = useRef<ImperativePanelHandle>(null);
  const activeChatTurnRef = useRef<{
    turnId: string;
    controller: AbortController;
    beforeGraph: ReturnType<FlowCanvasRef["getCurrentGraph"]> | null;
    previewGraphChanges: boolean;
    previewBaseRevision: string | null;
  } | null>(null);
  const conversationEndRef = useRef<HTMLDivElement | null>(null);
  const lastChatScrollRef = useRef('');
  const [pipelineLastUpdate, setPipelineLastUpdate] = useState<string>('Never');
  const [pipelineCreatedAt, setPipelineCreatedAt] = useState<string>('Never');
  const [configs, setConfigs] = useState<ChatbotConfig[]>([]);
  const [selectedConfig, setSelectedConfig] = useState<ChatbotConfig | null>(null);
  const [isConfigFormOpen, setIsConfigFormOpen] = useState(false);
  const [isConfigMenuOpen, setIsConfigMenuOpen] = useState(false);
  const [configToEdit, setConfigToEdit] = useState<ChatbotConfig | undefined>(undefined);
  const [versionsRefreshKey, setVersionsRefreshKey] = useState(0);
  const [isRestoringVersion, setIsRestoringVersion] = useState(false);
  const [isSettingMainVersion, setIsSettingMainVersion] = useState(false);
  const [isClearingAll, setIsClearingAll] = useState(false);
  const [isGeneratingProvenanceReport, setIsGeneratingProvenanceReport] = useState(false);
  const [isDownloadingProvO, setIsDownloadingProvO] = useState(false);
  const [workspaceResetKey, setWorkspaceResetKey] = useState(0);
  const [activeVersionUid, setActiveVersionUid] = useState(MAIN_PIPELINE_VERSION_UID);
  const [activeVersionName, setActiveVersionName] = useState('Main');
  const [activePipelineDescription, setActivePipelineDescription] = useState('');
  const [pipelineHighLevelPrompt, setPipelineHighLevelPrompt] = useState(
    () => workspaceStorage.getItem(PIPELINE_PROMPT_KEY) || "",
  );
  const activeVersionSaveTimeoutRef = useRef<number | null>(null);
  const activeVersionDirtyRef = useRef(false);
  const activeVersionUidRef = useRef(MAIN_PIPELINE_VERSION_UID);
  const activeVersionNameRef = useRef('Main');
  const hasLoadedConfigsRef = useRef(false);
  const defaultConfig = React.useMemo(() => getDefaultChatbotConfig(), []);
  const isLibraryOpen = panelPreferences.libraryOpen;
  const rightPanel = panelPreferences.rightPanel;

  useLayoutEffect(() => {
    const panel = libraryPanelRef.current;
    if (!panel) return;
    if (isLibraryOpen && panel.isCollapsed()) panel.expand(25);
    if (!isLibraryOpen && panel.isExpanded()) panel.collapse();
  }, [isLibraryOpen]);

  useLayoutEffect(() => {
    const panel = rightPanelRef.current;
    if (!panel) return;
    if (rightPanel && panel.isCollapsed()) panel.expand(25);
    if (!rightPanel && panel.isExpanded()) panel.collapse();
  }, [rightPanel]);

  useEffect(() => {
    if (chatSessionId) {
      workspaceStorage.setItem(CHAT_SESSION_KEY, chatSessionId);
    }
  }, [workspaceStorage, chatSessionId]);

  useEffect(() => {
    document.documentElement.classList.toggle("light", isLightMode);
    workspaceStorage.setItem(THEME_KEY, isLightMode ? "light" : "dark");
  }, [workspaceStorage, isLightMode]);

  useEffect(() => {
    workspaceStorage.setItem(PANEL_STATE_KEY, JSON.stringify(panelPreferences));
  }, [workspaceStorage, panelPreferences]);

  useEffect(() => {
    workspaceStorage.setItem(GRAPH_PREVIEW_KEY, String(previewGraphChanges));
    workspaceStorage.setItem(GRAPH_PREVIEW_DEFAULT_KEY, String(graphPreviewDefault()));
  }, [workspaceStorage, previewGraphChanges]);

  useEffect(() => {
    if (pipelineHighLevelPrompt) {
      workspaceStorage.setItem(PIPELINE_PROMPT_KEY, pipelineHighLevelPrompt);
    } else {
      workspaceStorage.removeItem(PIPELINE_PROMPT_KEY);
    }
  }, [workspaceStorage, pipelineHighLevelPrompt]);

  useEffect(() => {
    if (conversation.length === 0) return;
    workspaceStorage.setItem(
      CHAT_HISTORY_KEY,
      JSON.stringify({
        savedAt: new Date().toISOString(),
        sessionId: chatSessionId || null,
        conversation,
      })
    );
  }, [workspaceStorage, chatSessionId, conversation]);

  const formatConfigDescription = (config: ChatbotConfig) =>
    `${formatProviderLabel(config.provider)} / ${config.model}`;

  const pickPreferredConfig = useCallback(
    (configsList: ChatbotConfig[]) => {
      const savedConfigId = readSelectedChatbotConfigId();
      const savedConfig = savedConfigId
        ? configsList.find((config) => config.id === savedConfigId)
        : null;
      return savedConfig || configsList.find((config) => config.applicationProvided) || configsList.find((config) => config.provider === "openrouter") || configsList[0] || defaultConfig;
    },
    [defaultConfig]
  );

  const loadConfigurations = useCallback(async () => {
    try {
      const configsList = await fetchChatbotConfigs();
      setConfigs(configsList);
      setSelectedConfig((currentSelection) => {
        if (currentSelection?.id) {
          const refreshedConfig = configsList.find((config) => config.id === currentSelection.id);
          if (refreshedConfig) return refreshedConfig;
        }
        return pickPreferredConfig(configsList);
      });
    } catch (error) {
      console.error("Error loading configurations:", error);
      toast.error("Could not load model configurations", {
        id: "chatbot-configs-load",
        description: error instanceof Error ? error.message : String(error),
      });
      setConfigs([]);
      setSelectedConfig((currentSelection) => currentSelection || defaultConfig);
    } finally {
      hasLoadedConfigsRef.current = true;
    }
  }, [defaultConfig, pickPreferredConfig]);

  useEffect(() => {
    if (!hasLoadedConfigsRef.current) return;
    writeSelectedChatbotConfigId(selectedConfig?.id ?? null);
  }, [selectedConfig?.id]);

  // Compute pipeline overview from flowNodes
  const pipelineOverview = React.useMemo(() => {
    const fileCount = flowNodes.reduce((count, node) => {
      const files = node.data?.files || [];
      return count + files.length;
    }, 0);

    return {
      version: activeVersionName,
      description: activePipelineDescription,
      lastUpdate: pipelineLastUpdate,
      createdAt: pipelineCreatedAt,
      stepCount: flowNodes.length,
      fileCount
    };
  }, [activePipelineDescription, activeVersionName, flowNodes, pipelineLastUpdate, pipelineCreatedAt]);

  useEffect(() => {
    // Load saved pipeline timestamp (last update)
    const savedTimestamp = workspaceStorage.getItem('saved-pipeline-timestamp');
    if (savedTimestamp) {
      setPipelineLastUpdate(new Date(savedTimestamp).toLocaleString());
    }

    // Load created-at (if you have it)
    const savedCreatedAt = workspaceStorage.getItem('saved-pipeline-createdAt');
    if (savedCreatedAt) {
      setPipelineCreatedAt(new Date(savedCreatedAt).toLocaleString());
    }

    loadConfigurations();
  }, [workspaceStorage, loadConfigurations]);

  useEffect(() => {
    const last = conversation[conversation.length - 1];
    const fingerprint = JSON.stringify([last?.id, last?.content, last?.status, isProcessing, serverChat.pendingTurnId]);
    if (fingerprint === lastChatScrollRef.current) return;
    lastChatScrollRef.current = fingerprint;
    conversationEndRef.current?.scrollIntoView({
      behavior: conversation.length > 1 || isProcessing ? "smooth" : "auto",
      block: "end",
    });
  }, [conversation, isProcessing, serverChat.pendingTurnId]);

  const updateActiveVersionName = useCallback((name: string) => {
    activeVersionNameRef.current = name;
    setActiveVersionName(name);
  }, []);

  const updateActiveVersion = useCallback((uid: string, name?: string) => {
    const nextName = uid === MAIN_PIPELINE_VERSION_UID
      ? 'Main'
      : name !== undefined
        ? name
        : activeVersionNameRef.current;
    activeVersionUidRef.current = uid;
    activeVersionNameRef.current = nextName;
    setActiveVersionUid(uid);
    updateActiveVersionName(nextName);
  }, [updateActiveVersionName]);

  const applyActiveVersionTimestamps = useCallback((version: PipelineVersionSummary) => {
    if (version.updated_at) {
      setPipelineLastUpdate(new Date(version.updated_at).toLocaleString());
    }
    if (version.created_at) {
      setPipelineCreatedAt(new Date(version.created_at).toLocaleString());
    }
  }, []);

  const handleActiveVersionNameChange = useCallback((name: string) => {
    updateActiveVersionName(
      activeVersionUidRef.current === MAIN_PIPELINE_VERSION_UID
        ? 'Main'
        : name,
    );
  }, [updateActiveVersionName]);

  const flushActiveVersionSnapshot = useCallback(async () => {
    if (activeVersionSaveTimeoutRef.current) {
      window.clearTimeout(activeVersionSaveTimeoutRef.current);
      activeVersionSaveTimeoutRef.current = null;
    }
    if (!activeVersionDirtyRef.current) return null;
    if (!flowCanvasRef.current) return null;
    const version = await savePipelineActiveVersion(
      flowCanvasRef.current.getCurrentVersionGraph(),
      activeVersionUidRef.current,
      activeVersionNameRef.current,
    );
    activeVersionDirtyRef.current = false;
    setVersionsRefreshKey((key) => key + 1);
    applyActiveVersionTimestamps(version);
    return version;
  }, [applyActiveVersionTimestamps]);

  const scheduleActiveVersionSnapshot = useCallback(() => {
    activeVersionDirtyRef.current = true;
    if (activeVersionSaveTimeoutRef.current) {
      window.clearTimeout(activeVersionSaveTimeoutRef.current);
    }
    activeVersionSaveTimeoutRef.current = window.setTimeout(() => {
      activeVersionSaveTimeoutRef.current = null;
      void flushActiveVersionSnapshot().catch((error) => {
        console.warn("Failed to save active pipeline version:", error);
      });
    }, 600);
  }, [flushActiveVersionSnapshot]);

  useEffect(() => {
    return () => {
      activeChatTurnRef.current?.controller.abort();
      if (activeVersionSaveTimeoutRef.current) {
        window.clearTimeout(activeVersionSaveTimeoutRef.current);
      }
    };
  }, []);

  const onNodeSelect = useCallback((node: FlowNode | null, options?: { openInspector?: boolean }) => {
    setSelectedNode(node);
    if (node && options?.openInspector !== false) {
      setPanelPreferences((current) => ({ ...current, rightPanel: 'inspector' }));
    }
  }, []);

  const onNodeUpdate = useCallback((
    id: string,
    data: FlowNodeData,
    options?: { remapSubpipeline?: boolean },
  ) => {
    setFlowNodes(prev => prev.map(node =>
      node.id === id ? { ...node, data: { ...node.data, ...data } } : node
    ));
    setSelectedNode(prev =>
      prev?.id === id ? { ...prev, data } : prev
    );
    flowCanvasRef.current?.updateNode(id, data, options);
  }, []);

  const onNodesChange = useCallback((nodes: Node[]) => {
    setFlowNodes(nodes);
  }, []);

  const onDragStart = (event: React.DragEvent, nodeType: DragNodeType) => {
    event.dataTransfer.setData('application/reactflow', JSON.stringify(nodeType));
    event.dataTransfer.effectAllowed = 'move';
  };

  const handleTabChange = (value: string) => {
    setActiveTab(value);
  };

  const activeConfig = selectedConfig || defaultConfig;
  const hasActiveConfiguration = Boolean(activeConfig.id && configs.some((config) => config.id === activeConfig.id));

  const handleSendMessage = async () => {
    if (isProcessing || serverChat.pendingTurnId || !serverChat.ready || serverChat.error) return;
    const messageText = userInput;

    if (!messageText.trim()) {
      toast.error("Please enter a message", {
        description: "Your input is empty",
      });
      return;
    }

    setUserInput('');
    setIsProcessing(true);
    toast.loading("Processing your input", {
      id: CHAT_PROCESSING_TOAST_ID,
      description: "AI is thinking...",
    });

    const turnId = createChatTurnId();
    const newUserMessage = { role: 'user' as const, content: messageText, turnId };
    const updatedConversation = [...conversation, newUserMessage];
    setConversation(updatedConversation);
    const controller = new AbortController();
    const canvasGraph = flowCanvasRef.current?.getCurrentGraph() ?? null;
    const baselinePreviewGraph = flowCanvasRef.current?.getCurrentVersionGraph() ?? canvasGraph;
    const turnVersionUid = activeVersionUidRef.current;
    const turnVersionName = activeVersionNameRef.current;
    let previewBaseRevision = getGraphRevision();
    activeChatTurnRef.current = {
      turnId,
      controller,
      beforeGraph: canvasGraph,
      previewGraphChanges,
      previewBaseRevision,
    };

    try {
      // Finish the previous canvas snapshot before the agent starts mutating
      // its graph, in both direct and preview modes.
      await flushActiveVersionSnapshot();
      if (previewGraphChanges) {
        previewBaseRevision = getGraphRevision();
        if (activeChatTurnRef.current?.turnId === turnId) {
          activeChatTurnRef.current.previewBaseRevision = previewBaseRevision;
        }
      }
      const activeCfg = selectedConfig || defaultConfig;

      const res = await apiFetch(`${INLUMEN_API_URL}/simple_chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          turn_id: turnId,
          session_id: chatSessionId || null,
          conversation_id: chatSessionId || null,
          user_message: messageText,
          canvas_graph: canvasGraph,
          preview_changes: previewGraphChanges,
          active_version_uid: turnVersionUid,
          active_version_name: turnVersionName,
          model: activeCfg.model,
          llm_config: buildLLMRequestConfig(activeCfg),
        }),
      });

      if (activeChatTurnRef.current?.turnId !== turnId) return;

      if (res.status === 409) {
        const stopped = await res.json() as ChatApiResponse;
        if (stopped.status === "cancelled") {
          const restored = stopped.rollback_applied !== false;
          const message = stopped.assistant_message || (
            restored
              ? "Stopped. The pipeline from before this request was restored."
              : "Stopped, but the previous pipeline could not be restored automatically."
          );
          setConversation(prev => [...prev, { role: 'assistant', content: message }]);
          setCanvasSyncStatus({
            state: restored ? 'warning' : 'error',
            message,
          });
          if (restored) {
            toast.info("Pipeline agent stopped", { description: message });
          } else {
            toast.error("Pipeline agent stopped with a rollback error", { description: message });
          }
          return;
        }
      }

      if (!res.ok) {
        const errText = await res.text();
        throw new Error(`Chat failed (${res.status}): ${errText}`);
      }

      const data = await res.json() as ChatApiResponse;
      if (activeChatTurnRef.current?.turnId !== turnId) return;

      // Agent turns may create a separately saved reusable pipeline. Refresh
      // every mounted catalog consumer immediately instead of waiting for a
      // page reload or a manual library refresh.
      notifyReusablePipelineCatalogChanged();

      if (data.session_id && data.session_id !== chatSessionId) {
        setChatSessionId(data.session_id);
      }

      const sync = data.sync;
      const meaningfulGraphChange = Boolean(
        data.graph && hasGraphContentChanges(baselinePreviewGraph || { nodes: [], edges: [] }, data.graph),
      );
      const isPreviewProposal = Boolean(
        activeChatTurnRef.current?.previewGraphChanges
        && sync?.preview_pending
        && sync?.graph_changed !== false
        && data.graph
        && meaningfulGraphChange,
      );
      const responseText = sanitizeAssistantMessage(data.assistant_message);
      setConversation(prev => [...prev.map(message => message.turnId === turnId && message.role === 'user'
        ? { ...message, id: data.user_message_id } : message), {
        id: data.assistant_message_id,
        turnId,
        role: 'assistant',
        content: responseText,
        ...(isPreviewProposal ? { graphProposalStatus: 'pending' as const } : {}),
      }]);

      if (!flowCanvasRef.current) {
        setCanvasSyncStatus({
          state: 'warning',
          message: 'Chat completed, but the canvas was not mounted for graph sync.',
        });
        return;
      }

      const guardrailPassed = sync?.guardrail_passed !== false;
      const graphSafeToApply = sync?.graph_safe_to_apply ?? guardrailPassed;
      const syncMessage = sync?.message || 'The agent graph could not be verified.';

      if (!graphSafeToApply) {
        setCanvasSyncStatus({
          state: 'warning',
          message: syncMessage,
          updatedAt: sync?.updated_at ?? null,
        });
        toast.warning("Agent graph was not applied", {
          description: syncMessage,
        });
        return;
      }

      if (
        activeChatTurnRef.current?.previewGraphChanges
        && sync?.preview_pending
        && sync?.graph_changed !== false
        && data.graph
        && meaningfulGraphChange
      ) {
        setPendingGraphPreview({
          messageId: data.assistant_message_id,
          baseline: baselinePreviewGraph || { nodes: [], edges: [] },
          proposal: data.graph,
          expectedRevision: activeChatTurnRef.current.previewBaseRevision,
          versionUid: turnVersionUid,
          versionName: turnVersionName,
          requestMessage: messageText.trim(),
          stale: false,
          conversationMessageIndex: updatedConversation.length,
        });
        setCanvasSyncStatus({
          state: 'idle',
          message: 'A graph proposal is ready to review. Your saved pipeline is unchanged.',
          updatedAt: sync?.updated_at ?? null,
        });
        toast.info("Graph proposal ready", {
          description: "Review the changes before applying them to your canvas.",
        });
        return;
      }

      if (activeChatTurnRef.current?.previewGraphChanges) {
        setCanvasSyncStatus({ state: 'idle', message: syncMessage });
        toast.info("No graph changes to review", { description: syncMessage });
        return;
      }

      setCanvasSyncStatus({
        state: 'syncing',
        message: 'Applying validated agent graph changes to the canvas...',
      });

      // Assistant turns can replace the whole graph and its layout. The canvas
      // follows intermediate tool updates while the turn is active, then fits
      // the final validated graph once more here.
      const syncedGraph = await flowCanvasRef.current.syncFromBackend(data.graph, {
        fitView: true,
      });
      const visibleNodeCountBefore = Array.isArray(canvasGraph?.nodes)
        ? canvasGraph.nodes.length
        : 0;
      if (visibleNodeCountBefore === 0 && syncedGraph.nodes.length > 0) {
        setPipelineHighLevelPrompt(messageText.trim());
      }
      if (guardrailPassed) {
        scheduleActiveVersionSnapshot();
      }
      const nodeCount = sync?.node_count ?? syncedGraph.nodes.length;
      const edgeCount = sync?.edge_count ?? syncedGraph.edges.length;
      const updatedAt = sync?.updated_at ?? syncedGraph.updated_at;
      const appliedSyncMessage = sync?.message
        || `Canvas sync needs attention: ${nodeCount} node${nodeCount === 1 ? '' : 's'} and ${edgeCount} edge${edgeCount === 1 ? '' : 's'}.`;

      setCanvasSyncStatus({
        state: guardrailPassed ? 'idle' : 'warning',
        message: guardrailPassed ? '' : appliedSyncMessage,
        updatedAt,
      });

      if (!guardrailPassed) {
        toast.warning("Canvas sync guardrail", {
          description: appliedSyncMessage,
        });
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        return;
      }
      console.error("Error processing request:", error);
      setCanvasSyncStatus({
        state: 'error',
        message: error instanceof Error ? error.message : 'Chat or canvas sync failed.',
      });
      toast.error("An error occurred while processing your request", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      if (activeChatTurnRef.current?.turnId === turnId) {
        activeChatTurnRef.current = null;
        setIsProcessing(false);
      }
      toast.dismiss(CHAT_PROCESSING_TOAST_ID);
    }
  };

  const handleDiscardGraphPreview = () => {
    const preview = pendingGraphPreview;
    if (!preview) return;
    setConversation((current) => current.map((message, index) => (
      (preview.messageId ? message.id === preview.messageId : index === preview.conversationMessageIndex)
        ? {
            ...message,
            graphProposalStatus: 'discarded' as const,
          }
        : message
    )));
    void updateProposal(preview.messageId, 'discarded').catch(error => toast.warning(error.message));
    setPendingGraphPreview(null);
    setCanvasSyncStatus({ state: 'idle', message: 'Canvas is ready' });
    toast.info("Proposal discarded", { description: "Your saved pipeline was left unchanged." });
  };

  const handleApplyGraphPreview = async () => {
    const preview = pendingGraphPreview;
    const flowCanvas = flowCanvasRef.current;
    if (!preview || !flowCanvas || isApplyingGraphPreview || preview.stale) return;
    setIsApplyingGraphPreview(true);
    let graphSaved = false;
    try {
      await applyPipelineGraphPreview(
        preview.proposal as PipelineVersionGraph,
        preview.versionUid,
        preview.versionName,
        preview.expectedRevision || "",
      );
      graphSaved = true;
      const syncedGraph = await flowCanvas.syncFromBackend(preview.proposal, { fitView: true });
      if (graphNodeCount(preview.baseline) === 0 && syncedGraph.nodes.length > 0) {
        setPipelineHighLevelPrompt(preview.requestMessage);
      }
      scheduleActiveVersionSnapshot();
      setConversation((current) => current.map((message, index) => (
        (preview.messageId ? message.id === preview.messageId : index === preview.conversationMessageIndex)
          ? { ...message, graphProposalStatus: 'applied' as const }
          : message
      )));
      await updateProposal(preview.messageId, 'applied');
      setPendingGraphPreview(null);
      setCanvasSyncStatus({ state: 'idle', message: 'Graph proposal applied to the canvas.' });
      toast.success("Graph proposal applied", {
        description: `${syncedGraph.nodes.length} step${syncedGraph.nodes.length === 1 ? "" : "s"} on the canvas.`,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Could not apply this graph proposal.";
      if (graphSaved) {
        setPendingGraphPreview(null);
        const refreshMessage = `The proposal was saved, but the canvas could not refresh. Reload the saved graph before continuing. ${message}`;
        setCanvasSyncStatus({ state: 'warning', message: refreshMessage });
        toast.warning("Proposal saved; refresh needed", { description: refreshMessage });
        return;
      }
      const stale = /out of date|revision could not be verified|saved graph has changed/i.test(message);
      if (stale) {
        setPendingGraphPreview((current) => current ? { ...current, stale: true } : current);
      }
      setCanvasSyncStatus({ state: stale ? 'warning' : 'error', message });
      toast.error(stale ? "Proposal needs to be refreshed" : "Could not apply proposal", { description: message });
    } finally {
      setIsApplyingGraphPreview(false);
    }
  };

  const handleStopProcessing = () => {
    const activeTurn = activeChatTurnRef.current;
    if (!activeTurn) {
      if (serverChat.pendingTurnId) {
        void apiFetch(`${INLUMEN_API_URL}/simple_chat/cancel`, { method: 'POST',
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ turn_id: serverChat.pendingTurnId }) })
          .then(response => { if (!response.ok) throw new Error('The running request could not be stopped.'); })
          .catch(error => toast.error(error.message));
      }
      return;
    }

    // A preview never changed the live graph, so cancellation should leave any
    // local user edits made while the assistant was working alone.
    activeChatTurnRef.current = null;
    activeTurn.controller.abort();
    setIsProcessing(false);
    toast.dismiss(CHAT_PROCESSING_TOAST_ID);
    if (!activeTurn.previewGraphChanges && activeTurn.beforeGraph && flowCanvasRef.current) {
      flowCanvasRef.current.restoreGraphLocally(activeTurn.beforeGraph);
    }
    const stoppedMessage = activeTurn.previewGraphChanges
      ? "Stopped. The graph proposal was discarded; your canvas is unchanged."
      : "Stopped. Changes from the interrupted turn were discarded.";
    setConversation((current) => [
      ...current,
      {
        role: 'assistant',
        content: stoppedMessage,
      },
    ]);
    setCanvasSyncStatus({
      state: 'idle',
      message: 'Canvas is ready',
    });

    void apiFetch(`${INLUMEN_API_URL}/simple_chat/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        turn_id: activeTurn.turnId,
        session_id: chatSessionId || null,
      }),
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`Stop request failed (${response.status}): ${await response.text()}`);
        }
        const stopped = await response.json() as ChatApiResponse & { completed?: boolean };
        if (stopped.completed === false) {
          flowCanvasRef.current?.pauseBackendSync(30000);
        }
      })
      .catch((error) => {
        // The user-facing turn is already stopped. A transport failure here
        // must not resurrect a spinner or overwrite the restored local graph.
        console.warn("Background pipeline cancellation could not be confirmed:", error);
        flowCanvasRef.current?.pauseBackendSync(30000);
      });
  };

  const resetLocalConversation = useCallback(() => {
    resetServerChat();
    workspaceStorage.removeItem(CHAT_SESSION_KEY);
    workspaceStorage.removeItem(CHAT_HISTORY_KEY);
    workspaceStorage.removeItem(CHAT_TRANSCRIPT_KEY);
    setCanvasSyncStatus({
      state: 'idle',
      message: 'Canvas is ready',
    });
  }, [workspaceStorage, resetServerChat]);

  const handleClearConversation = async () => {
    try {
      await clearConversation(chatSessionId);
      resetLocalConversation();
      toast.success('Conversation cleared');
    } catch (failure) {
      toast.error(failure instanceof Error ? failure.message : 'Conversation could not be cleared.');
    }
  };

  const handleToggleLibrary = () => {
    setPanelPreferences((current) => ({
      ...current,
      libraryOpen: !current.libraryOpen,
    }));
  };

  const handleToggleRightPanel = (panel: Exclude<RightPanel, null>) => {
    setPanelPreferences((current) => ({
      ...current,
      rightPanel: current.rightPanel === panel ? null : panel,
    }));
  };

  const handleToggleVersionsPanel = async () => {
    if (rightPanel !== 'versions') {
      await flushActiveVersionSnapshot().catch((error) => {
        console.warn("Failed to refresh active pipeline version:", error);
      });
    }
    handleToggleRightPanel('versions');
  };

  const handleResetPanelLayout = () => {
    setPanelPreferences(DEFAULT_PANEL_PREFERENCES);
    toast.success("Layout reset", {
      description: "The canvas is focused and panels are back to their default state.",
    });
  };

  const buildConversationMarkdown = () => {
    const lines = [
      "# inLUMEN chat export",
      "",
      `Exported: ${new Date().toLocaleString()}`,
      `Model: ${formatConfigDescription(activeConfig)}`,
      "",
      ...conversation.flatMap((message) => [
        `## ${message.role === "user" ? "You" : "Pipeline Copilot"}`,
        "",
        ...(message.graphProposalStatus
          ? [`_${graphProposalStatusLabel(message.graphProposalStatus)}_`, ""]
          : []),
        message.content,
        "",
      ]),
    ];

    if (isProcessing) {
      lines.push("## Pipeline Copilot", "", "_Response in progress at export time._", "");
    }

    return lines.join("\n");
  };

  const handleSaveConversation = () => {
    if (conversation.length === 0) {
      toast.error("Nothing to save", {
        description: "Start a chat before saving the transcript.",
      });
      return;
    }

    workspaceStorage.setItem(
      CHAT_TRANSCRIPT_KEY,
      JSON.stringify({
        savedAt: new Date().toISOString(),
        sessionId: chatSessionId || null,
        model: formatConfigDescription(activeConfig),
        conversation,
      })
    );

    toast.success("Chat saved", {
      description: "Transcript saved locally in this browser.",
    });
  };

  const handleExportConversation = () => {
    if (conversation.length === 0) {
      toast.error("Nothing to export", {
        description: "Start a chat before exporting the transcript.",
      });
      return;
    }

    const blob = new Blob([buildConversationMarkdown()], {
      type: "text/markdown;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `inlumen-chat-${createDownloadTimestamp()}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);

    toast.success("Chat exported", {
      description: "Transcript downloaded as Markdown.",
    });
  };

  const handleSaveWorkflow = () => {
    workspaceStorage.setItem('ai-workflow-nodes', JSON.stringify(flowNodes));
    toast.success("Workflow saved", {
      description: "Your AI workflow has been saved",
    });
  };

  const handleCreateConfig = () => {
    setIsConfigMenuOpen(false);
    setConfigToEdit(undefined);
    setIsConfigFormOpen(true);
  };

  const handleEditConfig = (config: ChatbotConfig) => {
    if (config.readOnly) return;
    setIsConfigMenuOpen(false);
    setConfigToEdit(config);
    setIsConfigFormOpen(true);
  };

  const handleDeleteConfig = async (id: string) => {
    if (window.confirm("Are you sure you want to delete this configuration?")) {
      try {
        const success = await deleteChatbotConfig(id);
        if (success) {
          const updatedConfigs = await fetchChatbotConfigs();
          setConfigs(updatedConfigs);

          if (selectedConfig?.id === id) {
            setSelectedConfig(pickPreferredConfig(updatedConfigs));
          }

          toast.success("Configuration deleted successfully");
        }
      } catch (error) {
        console.error("Error deleting configuration:", error);
        toast.error("Failed to delete configuration");
      }
    }
  };

  const handleConfigSaved = (config: ChatbotConfig) => {
    loadConfigurations();
    setSelectedConfig(config);
    toast.success("Configuration saved successfully");
  };

  const handleSelectConfig = (config: ChatbotConfig) => {
    setSelectedConfig(config);
    toast.info(`Activated: ${config.name}`, {
      description: `Using ${formatConfigDescription(config)}`
    });
  };

  const handleSuggestionClick = (prompt: string) => {
    setUserInput(prompt);
  };

  const handleBlankPipeline = () => {
    updateActiveVersion(MAIN_PIPELINE_VERSION_UID, 'Main');
    setPipelineHighLevelPrompt("");
    setFlowNodes([]);
    setSelectedNode(null);
    workspaceStorage.removeItem('ai-flow-nodes');
    workspaceStorage.removeItem('ai-flow-edges');
    toast.success("Blank pipeline created");
  };

  const handleSavePipeline = () => {
    const timestamp = new Date().toISOString();
    const existingCreatedAt = workspaceStorage.getItem('saved-pipeline-createdAt');
    if (!existingCreatedAt) {
      workspaceStorage.setItem('saved-pipeline-createdAt', timestamp);
      setPipelineCreatedAt(new Date(timestamp).toLocaleString());
    } else {
      setPipelineCreatedAt(new Date(existingCreatedAt).toLocaleString());
    }
    workspaceStorage.setItem('saved-pipeline-nodes', JSON.stringify(flowNodes));
    workspaceStorage.setItem('saved-pipeline-timestamp', timestamp);
    setPipelineLastUpdate(new Date(timestamp).toLocaleString());
    toast.success("Pipeline saved", {
      description: "Your pipeline will persist on next visit"
    });
  };

  const handleVersionSaved = (version: PipelineVersionSummary) => {
    setVersionsRefreshKey((key) => key + 1);
    applyActiveVersionTimestamps(version);
  };

  const handleOverviewUpdated = useCallback((overview: {
    version?: string;
    description?: string;
    activeVersionUid?: string;
    updatedAt?: string | null;
    createdAt?: string | null;
  }) => {
    const nextVersionName = overview.version?.trim();
    if (nextVersionName && nextVersionName !== activeVersionName) {
      updateActiveVersionName(
        (overview.activeVersionUid ?? activeVersionUidRef.current) === MAIN_PIPELINE_VERSION_UID
          ? 'Main'
          : nextVersionName,
      );
      setVersionsRefreshKey((key) => key + 1);
    }
    if (overview.description !== undefined) {
      setActivePipelineDescription(overview.description);
    }
    if (overview.activeVersionUid) {
      activeVersionUidRef.current = overview.activeVersionUid;
      setActiveVersionUid(overview.activeVersionUid);
    }
    if (overview.updatedAt) {
      setPipelineLastUpdate(new Date(overview.updatedAt).toLocaleString());
    }
    if (overview.createdAt) {
      setPipelineCreatedAt(new Date(overview.createdAt).toLocaleString());
    }
  }, [activeVersionName, updateActiveVersionName]);

  const handleRestoreVersion = async (version: PipelineVersionSummary) => {
    if (!flowCanvasRef.current) {
      toast.error("Canvas is not ready for restore");
      return;
    }

    try {
      setIsRestoringVersion(true);
      await flushActiveVersionSnapshot();
      const restored = await restorePipelineVersion(version.uid);
      const syncedGraph = await flowCanvasRef.current.syncFromBackend(restored.graph, {
        fitView: true,
      });
      updateActiveVersion(restored.version.uid, restored.version.name);
      setActivePipelineDescription(restored.version.description ?? '');
      applyActiveVersionTimestamps(restored.version);
      setVersionsRefreshKey((key) => key + 1);

      const updatedAt = restored.version.updated_at ?? syncedGraph.updated_at ?? null;
      setCanvasSyncStatus({
        state: 'idle',
        message: '',
        updatedAt,
      });
      toast.success("Version restored", {
        description: restored.version.name,
      });
    } catch (error) {
      console.error("Error restoring version:", error);
      toast.error("Failed to restore version", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsRestoringVersion(false);
    }
  };

  const handleSetMainVersion = async (version: PipelineVersionSummary) => {
    if (!flowCanvasRef.current) {
      toast.error("Canvas is not ready");
      return;
    }
    if (version.is_main || version.uid === MAIN_PIPELINE_VERSION_UID) return;

    try {
      setIsSettingMainVersion(true);
      await flushActiveVersionSnapshot();
      const result = await setPipelineVersionAsMain(version.uid);
      const syncedGraph = await flowCanvasRef.current.syncFromBackend(result.graph, {
        fitView: true,
      });
      updateActiveVersion(MAIN_PIPELINE_VERSION_UID, 'Main');
      setActivePipelineDescription(result.version.description ?? '');
      applyActiveVersionTimestamps(result.version);
      setVersionsRefreshKey((key) => key + 1);

      const updatedAt = result.version.updated_at ?? syncedGraph.updated_at ?? null;
      setCanvasSyncStatus({
        state: 'idle',
        message: '',
        updatedAt,
      });
      toast.success("Main updated", {
        description: `${version.name} is now Main`,
      });
    } catch (error) {
      console.error("Error setting Main version:", error);
      toast.error("Failed to set Main version", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsSettingMainVersion(false);
    }
  };

  const handleVersionDeleted = async (version: PipelineVersionSummary) => {
    if (!flowCanvasRef.current) {
      updateActiveVersion(MAIN_PIPELINE_VERSION_UID, 'Main');
      setVersionsRefreshKey((key) => key + 1);
      return;
    }

    if (activeVersionSaveTimeoutRef.current) {
      window.clearTimeout(activeVersionSaveTimeoutRef.current);
      activeVersionSaveTimeoutRef.current = null;
    }

    try {
      setIsRestoringVersion(true);
      if (activeVersionUidRef.current !== version.uid) {
        await flushActiveVersionSnapshot().catch((error) => {
          console.warn("Failed to save active version before switching to Main:", error);
        });
      }
      const restored = await restorePipelineVersion(MAIN_PIPELINE_VERSION_UID);
      const syncedGraph = await flowCanvasRef.current.syncFromBackend(restored.graph, {
        fitView: true,
      });
      updateActiveVersion(MAIN_PIPELINE_VERSION_UID, 'Main');
      setActivePipelineDescription(restored.version.description ?? '');
      applyActiveVersionTimestamps(restored.version);
      setVersionsRefreshKey((key) => key + 1);

      const updatedAt = restored.version.updated_at ?? syncedGraph.updated_at ?? null;
      setCanvasSyncStatus({
        state: 'idle',
        message: '',
        updatedAt,
      });
      toast.success("Version deleted", {
        description: `${version.name} was deleted. Main is now active.`,
      });
    } catch (error) {
      console.error("Error restoring Main after version delete:", error);
      toast.error("Version deleted, but failed to switch to Main", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsRestoringVersion(false);
    }
  };

  const handleClearAll = async () => {
    if (activeVersionSaveTimeoutRef.current) {
      window.clearTimeout(activeVersionSaveTimeoutRef.current);
      activeVersionSaveTimeoutRef.current = null;
    }
    activeVersionDirtyRef.current = false;

    try {
      setIsClearingAll(true);
      setIsRestoringVersion(true);
      const result = await clearPipelineWorkspace(chatSessionId || null);
      const syncedGraph = flowCanvasRef.current
        ? await flowCanvasRef.current.syncFromBackend(result.graph, { fitView: true })
        : null;

      updateActiveVersion(MAIN_PIPELINE_VERSION_UID, 'Main');
      setActivePipelineDescription(result.version.description ?? '');
      applyActiveVersionTimestamps(result.version);
      setFlowNodes([]);
      setSelectedNode(null);
      setPipelineHighLevelPrompt("");
      resetLocalConversation();
      setWorkspaceResetKey((key) => key + 1);
      workspaceStorage.removeItem('ai-flow');
      workspaceStorage.removeItem('ai-flow-nodes');
      workspaceStorage.removeItem('ai-flow-edges');
      setVersionsRefreshKey((key) => key + 1);

      const updatedAt = result.version.updated_at ?? syncedGraph?.updated_at ?? null;
      setCanvasSyncStatus({
        state: 'idle',
        message: '',
        updatedAt,
      });
      if (result.status === "partial") {
        toast.warning("Workspace graph cleared", {
          description: "Some object-storage files could not be removed. Check the backend logs before release.",
        });
      } else {
        toast.success("Workspace cleared", {
          description: "Pipelines, files, runs, outputs, chat, provenance, and generation history were deleted.",
        });
      }
    } catch (error) {
      console.error("Error clearing workspace:", error);
      toast.error("Failed to clear workspace", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsRestoringVersion(false);
      setIsClearingAll(false);
    }
  };

  const handleGenerateProvenanceReport = async () => {
    try {
      setIsGeneratingProvenanceReport(true);
      await flushActiveVersionSnapshot().catch((error) => {
        console.warn("Failed to save active version before provenance report:", error);
      });
      const blob = await fetchProvenanceReport(activeVersionUidRef.current);
      const safeVersionName = safeDownloadLabel(activeVersionNameRef.current || "main");
      downloadBlob(blob, `inlumen-provenance-${safeVersionName}.pdf`);
      toast.success("Provenance report generated", {
        description: `${activeVersionNameRef.current || 'Main'} report downloaded as PDF.`,
      });
    } catch (error) {
      console.error("Error generating provenance report:", error);
      toast.error("Failed to generate provenance report", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsGeneratingProvenanceReport(false);
    }
  };

  const handleDownloadProvO = async () => {
    try {
      setIsDownloadingProvO(true);
      await flushActiveVersionSnapshot().catch((error) => {
        console.warn("Failed to save active version before PROV-O export:", error);
      });
      const blob = await fetchProvenanceProvO(activeVersionUidRef.current);
      const safeVersionName = safeDownloadLabel(activeVersionNameRef.current || "main");
      downloadBlob(blob, `inlumen-provenance-${safeVersionName}.jsonld`);
      toast.success("PROV-O provenance exported", {
        description: `${activeVersionNameRef.current || 'Main'} downloaded as JSON-LD.`,
      });
    } catch (error) {
      console.error("Error exporting PROV-O provenance:", error);
      toast.error("Failed to export PROV-O provenance", {
        description: error instanceof Error ? error.message : "Unknown error occurred",
      });
    } finally {
      setIsDownloadingProvO(false);
    }
  };

  const handleRemoveNode = (nodeId: string) => {
    setFlowNodes(prev => prev.filter(node => node.id !== nodeId));
    if (selectedNode?.id === nodeId) {
      setSelectedNode(null);
    }
    toast.success("Node removed");
  };

  const handleRemoveEdge = (edgeId: string) => {
    toast.success("Connection removed");
  };

  const showFlowLayout = activeTab === 'lab' || activeTab === 'overview' || activeTab === 'simulate';

  return (
    <div className="h-screen w-screen flex flex-col overflow-hidden animate-fade-in bg-background text-foreground transition-colors">
      <Toolbar
        isLightMode={isLightMode}
        onToggleLightMode={() => setIsLightMode(!isLightMode)}
        isLibraryOpen={isLibraryOpen}
        isInspectorOpen={rightPanel === 'inspector'}
        isChatOpen={rightPanel === 'chat'}
        isVersionsOpen={rightPanel === 'versions'}
        activeVersionName={activeVersionName}
        onToggleLibrary={handleToggleLibrary}
        onToggleInspector={() => handleToggleRightPanel('inspector')}
        onToggleChat={() => handleToggleRightPanel('chat')}
        onToggleVersions={() => { void handleToggleVersionsPanel(); }}
        onClearAll={() => { void handleClearAll(); }}
        onGenerateProvenanceReport={() => { void handleGenerateProvenanceReport(); }}
        onDownloadProvO={() => { void handleDownloadProvO(); }}
        onOpenHelp={() => setIsHelpOpen(true)}
        onOpenSettings={() => setIsSettingsOpen(true)}
        isClearingAll={isClearingAll}
        isGeneratingProvenanceReport={isGeneratingProvenanceReport}
        isDownloadingProvO={isDownloadingProvO}
      />

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {showFlowLayout ? (
          <ResizablePanelGroup
            direction="horizontal"
            className="min-w-0 flex-1"
            autoSaveId="inlumen-workspace-panels-v3"
          >
            <ResizablePanel
              ref={libraryPanelRef}
              id="library-panel"
              order={1}
              defaultSize={isLibraryOpen ? 25 : 0}
              minSize={18}
              maxSize={32}
              collapsible
              collapsedSize={0}
            >
              {isLibraryOpen ? (
                <Suspense fallback={<p role="status" className="p-4">Loading panel…</p>}><Sidebar
                  className="h-full w-full bg-card/95"
                  onDragStart={onDragStart}
                  onAddNode={(nodeType) => flowCanvasRef.current?.addLibraryNode(nodeType)}
                  activeTab={activeTab}
                  onTabChange={handleTabChange}
                  onBlankPipeline={handleBlankPipeline}
                  onSavePipeline={handleSavePipeline}
                  pipelineOverview={pipelineOverview}
                  activeVersionUid={activeVersionUid}
                  onOverviewUpdated={handleOverviewUpdated}
                  activeChatbotConfig={activeConfig}
                  workspaceResetKey={workspaceResetKey}
                  getCurrentPipelineGraph={() => flowCanvasRef.current?.getCurrentVersionGraph() || { nodes: [], edges: [] }}
                  currentPipelineName={activeVersionName}
                  currentPipelineDescription={activePipelineDescription}
                  onGenerateRuntimeCode={() => flowCanvasRef.current?.openCodeGeneration()}
                  onImportRuntimePackages={() => flowCanvasRef.current?.openTaskPackageImport()}
                /></Suspense>
              ) : null}
            </ResizablePanel>
            <ResizableHandle
              id="library-panel-handle"
              className={cn(!isLibraryOpen && "hidden")}
              withHandle
            />

            <ResizablePanel
              id="canvas-panel"
              order={2}
              defaultSize={isLibraryOpen ? (rightPanel ? 50 : 75) : (rightPanel ? 75 : 100)}
              minSize={35}
            >
              <div className="h-full bg-background" data-tour="canvas">
                <WrappedFlowCanvas
                  onNodeSelect={onNodeSelect}
                  onNodesChange={onNodesChange}
                  onRemoveNode={handleRemoveNode}
                  onRemoveEdge={handleRemoveEdge}
                  isLightMode={isLightMode}
                  activeChatbotConfig={activeConfig}
                  pipelinePrompt={pipelineHighLevelPrompt || activePipelineDescription}
                  onVersionSaved={handleVersionSaved}
                  onCanvasEdited={scheduleActiveVersionSnapshot}
                  onActiveVersionChange={updateActiveVersion}
                  onActiveVersionNameChange={handleActiveVersionNameChange}
                  onPipelineDescriptionChange={setActivePipelineDescription}
                  followAssistantDrawing={isProcessing && !previewGraphChanges}
                  workspaceResetKey={workspaceResetKey}
                  previewGraphChanges={previewGraphChanges}
                  onPreviewGraphChangesChange={setPreviewGraphChanges}
                  flowCanvasRef={flowCanvasRef}
                />
              </div>
            </ResizablePanel>

            <ResizableHandle
              id="right-panel-handle"
              className={cn(!rightPanel && "hidden")}
              withHandle
            />
            <ResizablePanel
              ref={rightPanelRef}
              id="right-panel"
              order={3}
              defaultSize={rightPanel ? 25 : 0}
              minSize={20}
              maxSize={38}
              collapsible
              collapsedSize={0}
            >
              {rightPanel ? (
                rightPanel === 'inspector' ? (
                    <Suspense fallback={<p role="status" className="p-4">Loading panel…</p>}><PropertiesPanel
                      className="bg-card/95"
                      selectedNode={selectedNode}
                      onNodeUpdate={onNodeUpdate}
                      onRemoveNode={handleRemoveNode}
                      onGenerateCode={(nodeId) => {
                        flowCanvasRef.current?.openCodeGeneration([nodeId]);
                      }}
                      activeChatbotConfig={activeConfig}
                    /></Suspense>
                  ) : rightPanel === 'chat' ? (
                  <ChatPanel
                      activeConfig={activeConfig}
                      conversation={conversation}
                      conversationEndRef={conversationEndRef}
                  canvasSyncStatus={canvasSyncStatus}
                  isProcessing={isProcessing || Boolean(serverChat.pendingTurnId)}
                  canSend={serverChat.ready && !serverChat.error}
                  historyError={serverChat.error}
                  hasOlder={serverChat.hasOlder}
                  loadingOlder={serverChat.loadingOlder}
                  onLoadOlder={() => { void serverChat.loadOlder(); }}
                  userInput={userInput}
                      promptSuggestions={CHAT_PROMPT_SUGGESTIONS}
                      formatConfigDescription={formatConfigDescription}
                      onUserInputChange={setUserInput}
                      onSendMessage={handleSendMessage}
                      onStopProcessing={handleStopProcessing}
                      onClearConversation={handleClearConversation}
                      onSaveConversation={handleSaveConversation}
                  onExportConversation={handleExportConversation}
                  onSuggestionClick={handleSuggestionClick}
                />
                  ) : (
                    <Suspense fallback={<p role="status" className="p-4">Loading panel…</p>}><VersionsPanel
                      className="bg-card/95"
                      refreshKey={versionsRefreshKey}
                      activeVersionUid={activeVersionUid}
                      isRestoring={isRestoringVersion || isSettingMainVersion}
                      onRestoreVersion={(version) => { void handleRestoreVersion(version); }}
                      onSetMainVersion={(version) => { void handleSetMainVersion(version); }}
                      onVersionDeleted={handleVersionDeleted}
                    /></Suspense>
                  )
              ) : null}
            </ResizablePanel>
          </ResizablePanelGroup>
        ) : (
          <div className="flex-1 flex items-center justify-center text-muted-foreground">
            Select a tab.
          </div>
        )}
      </div>

      <Tutorial open={tutorial.open} onClose={tutorial.close} />

      <Dialog open={isHelpOpen} onOpenChange={setIsHelpOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <HelpCircle className="h-5 w-5 text-emerald-500" />
              inLUMEN Help
            </DialogTitle>
            <DialogDescription>
              A compact guide for working efficiently on laptop-sized screens.
            </DialogDescription>
          </DialogHeader>

          <div className="grid gap-3 text-sm">
            <div className="rounded-xl border border-border bg-muted/35 p-3">
              <div className="mb-1 flex items-center gap-2 font-medium">
                <PanelLeft className="h-4 w-4 text-emerald-500" />
                Panels
              </div>
              Use the header toggles to show only what you need: Library, Inspector, Chat, and Versions.
            </div>
            <div className="rounded-xl border border-border bg-muted/35 p-3">
              <div className="mb-1 flex items-center gap-2 font-medium">
                <Keyboard className="h-4 w-4 text-emerald-500" />
                Chat shortcuts
              </div>
              Press Enter to send a message. Press Shift+Enter to add a new line. Save stores the transcript locally; Export downloads it as Markdown.
            </div>
            <div className="rounded-xl border border-border bg-muted/35 p-3">
              <div className="mb-1 flex items-center gap-2 font-medium">
                <SlidersHorizontal className="h-4 w-4 text-emerald-500" />
                Canvas workflow
              </div>
              Select a node to open the Inspector automatically. Use canvas Save to create a named version.
            </div>
            <TutorialHelpEntry onStart={() => { setIsHelpOpen(false); tutorial.start(); }} />
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={isSettingsOpen} onOpenChange={setIsSettingsOpen}>
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Settings className="h-5 w-5 text-emerald-500" />
              Workspace Settings
            </DialogTitle>
            <DialogDescription>
              Control the workspace layout and appearance without leaving the canvas.
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            <div className="rounded-xl border border-border bg-muted/30 p-3">
              <div className="mb-3 text-sm font-medium">Appearance</div>
              <Button
                variant="outline"
                className="w-full justify-start"
                onClick={() => setIsLightMode((current) => !current)}
              >
                {isLightMode ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
                {isLightMode ? "Switch to dark mode" : "Switch to light mode"}
              </Button>
            </div>

            <div className="rounded-xl border border-border bg-muted/30 p-3">
              <div className="mb-3 text-sm font-medium">Panel visibility</div>
              <div className="grid grid-cols-4 gap-2">
                <Button
                  variant={isLibraryOpen ? "default" : "outline"}
                  size="sm"
                  onClick={handleToggleLibrary}
                >
                  <PanelLeft className="h-4 w-4" />
                  Library
                </Button>
                <Button
                  variant={rightPanel === 'inspector' ? "default" : "outline"}
                  size="sm"
                  onClick={() => handleToggleRightPanel('inspector')}
                >
                  <SlidersHorizontal className="h-4 w-4" />
                  Inspector
                </Button>
                <Button
                  variant={rightPanel === 'chat' ? "default" : "outline"}
                  size="sm"
                  onClick={() => handleToggleRightPanel('chat')}
                >
                  <MessageSquare className="h-4 w-4" />
                  Chat
                </Button>
                <Button
                  variant={rightPanel === 'versions' ? "default" : "outline"}
                  size="sm"
                  onClick={handleToggleVersionsPanel}
                >
                  <RotateCcw className="h-4 w-4" />
                  Versions
                </Button>
              </div>
              <Button
                variant="ghost"
                size="sm"
                className="mt-3 w-full justify-start text-muted-foreground"
                onClick={handleResetPanelLayout}
              >
                <RotateCcw className="h-4 w-4" />
                Reset to focused canvas layout
              </Button>
            </div>

            <div className="rounded-xl border border-border bg-muted/30 p-3">
              <div className="mb-2 flex items-center gap-2 text-sm font-medium">
                <Key className="h-4 w-4 text-emerald-500" />
                LLM configuration
              </div>
              {canManageSharedLLM && (
                <Button variant="outline" className="mb-3 w-full" onClick={() => {
                  setIsSettingsOpen(false);
                  setIsSharedLLMSettingsOpen(true);
                }}>Manage shared LLM</Button>
              )}
              <p className="mb-3 text-xs text-muted-foreground">
                {hasActiveConfiguration && activeConfig.applicationProvided
                  ? "Application-provided LLM · Managed by your administrator. No API key needed."
                  : "The design model powers Pipeline Chat; the code model generates runtime code."}
              </p>
              {hasActiveConfiguration && <div className="mb-3 rounded-md bg-background/70 p-3 text-xs text-muted-foreground space-y-1">
                <div>
                  <span className="font-medium text-foreground">Provider:</span>{" "}
                  {formatProviderLabel(activeConfig.provider)}
                </div>
                <div>
                  <span className="font-medium text-foreground">Model:</span>{" "}
                  {activeConfig.model}
                </div>
                <div>
                  <span className="font-medium text-foreground">Code generation:</span>{" "}
                  {activeConfig.codegenModel?.trim() || "Not configured"}
                </div>
                <div className="truncate">
                  <span className="font-medium text-foreground">Base URL:</span>{" "}
                  {activeConfig.baseUrl}
                </div>
              </div>}
              <DropdownMenu open={isConfigMenuOpen} onOpenChange={setIsConfigMenuOpen}>
                <DropdownMenuTrigger asChild>
                  <Button variant="outline" className="w-full justify-between">
                    <span className="min-w-0 truncate text-left">
                      {hasActiveConfiguration ? formatConfigDescription(activeConfig) : "No LLM configured"}
                    </span>
                    <ChevronDown className="h-4 w-4 shrink-0 opacity-60" />
                  </Button>
                </DropdownMenuTrigger>

                <DropdownMenuContent
                  align="start"
                  className="w-(--radix-dropdown-menu-trigger-width) min-w-[320px] rounded-xl border-border bg-popover p-2 text-popover-foreground"
                >
                  <DropdownMenuLabel className="px-3 pt-2 text-xs uppercase tracking-[0.22em] text-muted-foreground">
                    Saved LLM Configurations
                  </DropdownMenuLabel>
                  <DropdownMenuSeparator />

                  {configs.length > 0 ? (
                    configs.map((config) => (
                      <DropdownMenuItem
                        key={config.id}
                        className="flex cursor-pointer items-start justify-between gap-2 rounded-lg px-3 py-3 focus:bg-emerald-500/10 data-highlighted:bg-emerald-500/10"
                        onClick={() => handleSelectConfig(config)}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-sm font-medium">
                            {config.name}
                          </div>
                          {config.applicationProvided && (
                            <p className="text-xs text-muted-foreground">Managed by your administrator · No API key needed</p>
                          )}
                          <div
                            className={cn(
                              "truncate text-xs text-muted-foreground",
                              selectedConfig?.id === config.id && "text-emerald-500",
                            )}
                          >
                            {formatConfigDescription(config)}
                          </div>
                        </div>
                        {!config.readOnly && (
                          <div className="flex items-center gap-1">
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7 rounded-full text-muted-foreground hover:bg-muted hover:text-foreground"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleEditConfig(config);
                              }}
                            >
                              <Edit className="h-3.5 w-3.5" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7 rounded-full text-rose-500 hover:bg-rose-500/10"
                              onClick={(e) => {
                                e.stopPropagation();
                                if (config.id) handleDeleteConfig(config.id);
                              }}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        )}
                      </DropdownMenuItem>
                    ))
                  ) : (
                    <DropdownMenuItem
                      disabled
                      className="rounded-lg px-3 py-3 text-xs text-muted-foreground opacity-100"
                    >
                      No saved LLM configurations yet.
                    </DropdownMenuItem>
                  )}

                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    className="flex cursor-pointer items-center gap-2 rounded-lg px-3 py-3 text-emerald-600 focus:bg-emerald-500/10 data-highlighted:bg-emerald-500/10"
                    onClick={handleCreateConfig}
                  >
                    <PlusCircle className="h-4 w-4" />
                    <span>New Configuration</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {pendingGraphPreview && (
        <Suspense fallback={<div role="status" className="fixed inset-0 z-50 grid place-items-center bg-background/70 text-sm text-muted-foreground">Loading graph preview…</div>}>
          <GraphChangePreviewDialog
            open
            baseline={pendingGraphPreview.baseline}
            proposal={pendingGraphPreview.proposal}
            stale={pendingGraphPreview.stale}
            isApplying={isApplyingGraphPreview}
            onApply={() => { void handleApplyGraphPreview(); }}
            onDiscard={handleDiscardGraphPreview}
          />
        </Suspense>
      )}

      {isSharedLLMSettingsOpen && canManageSharedLLM && <ApplicationLLMSettings
        onClose={() => setIsSharedLLMSettingsOpen(false)}
        onSaved={() => { void loadConfigurations(); }}
      />}

      <ChatbotConfigForm
        isOpen={isConfigFormOpen}
        onClose={() => setIsConfigFormOpen(false)}
        initialConfig={configToEdit}
        onConfigSaved={handleConfigSaved}
      />
    </div>
  );
};

export default Index;
