import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { getGraphRevision, subscribePersistence, persistenceEpoch, getPersistenceState } from '@/features/flow/persistenceState';
import { normalizeGraph } from '@/features/flow/flowGraph';
import { readNodeFile } from '@/features/nodes/nodePersistence';

import { apiFetch } from '@/lib/apiFetch';
import { libraryItemKeyboardProps } from '@/components/libraryItemKeyboard';
import {
  buildDeploymentZip,
  safeZipPath,
  type DeploymentBundleFile,
} from '@/features/deployment/deploymentBundleZip';
import { INLUMEN_API_URL } from '@/config/api';
import type { ChatbotConfig } from '@/features/chat/chatbotService';
import { cn } from "@/lib/utils";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  MAIN_PIPELINE_VERSION_UID,
  fetchPipelineGraph,
  updatePipelineOverviewMetadata,
} from '@/features/flow/flowPersistence';
import {
  Plus,
  LayoutGrid,
  Beaker,
  PlayCircle,
  BarChart3,
  Calendar,
  FileText,
  Hash,
  Paperclip,
  Download,
  PackageOpen,
  Wand2,
  Puzzle,
  ChevronDown,
  ChevronRight,
  Search,
  Eye,
} from 'lucide-react';
import {
  createNodeDataFromDefinition,
  createNodeDataFromPluginTemplate,
  fetchNodeDefinitions,
  getFallbackNodeDefinitions,
  groupNodeDefinitions,
} from '@/features/nodes/registry/nodeRegistry';
import {
  getNodeDefinitionColorClasses,
  getNodeDefinitionIcon,
} from '@/features/nodes/registry/iconRegistry';
import type { NodeDefinition } from '@/features/nodes/registry/types';
import { ReusablePipelineViewerDialog } from '@/components/subpipeline/ReusablePipelineViewerDialog';
import { ReusablePipelineManagerDialog } from '@/components/subpipeline/ReusablePipelineManagerDialog';
import { PluginManagerDialog } from '@/components/plugins/PluginManagerDialog';
import { usePluginRegistry } from '@/features/plugins/pluginRegistry';
import { pluginToTemplate } from '@/features/plugins/pluginTemplates';
import { PipelineRunPanel } from '@/components/runs/PipelineRunPanel';
import { publicPortsForSubpipeline } from '@/features/flow/subpipeline';
import {
  fetchReusablePipelines,
  REUSABLE_PIPELINE_CATALOG_CHANGED_EVENT,
  type ReusablePipelineSummary,
} from '@/features/flow/subpipelinePersistence';
import {
  buildArgoBundleRequest,
  buildDagsterBundleRequest,
} from '@/features/deployment/deploymentBundleRequest';

interface PipelineOverview {
  version: string;
  description: string;
  lastUpdate: string;
  createdAt: string; 
  stepCount: number;
  fileCount: number;
}

type PipelineOverviewUpdate = {
  version?: string;
  description?: string;
  activeVersionUid?: string;
  updatedAt?: string | null;
  createdAt?: string | null;
};

// Above this many entries a palette group offers a filter box.
const PALETTE_FILTER_THRESHOLD = 5;

type PaletteGroupProps = {
  title: string;
  count: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  actionLabel: string;
  onAction: () => void;
  filter: string;
  onFilterChange: (value: string) => void;
  matchCount: number;
  children: React.ReactNode;
};

/** A collapsible palette group with compact rows and a filter once it grows long. */
export function PaletteGroup({
  title, count, open, onOpenChange, actionLabel, onAction, filter, onFilterChange, matchCount, children,
}: PaletteGroupProps) {
  const query = filter.trim();
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          className="flex items-center gap-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground hover:text-foreground"
          aria-expanded={open}
          onClick={() => onOpenChange(!open)}
        >
          {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          {title}
          {count > 0 && <span className="font-normal normal-case">({count})</span>}
        </button>
        <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={onAction}>
          {actionLabel}
        </Button>
      </div>
      {open && (
        <>
          {count > PALETTE_FILTER_THRESHOLD && (
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                aria-label={`Filter ${title.toLowerCase()}`}
                value={filter}
                onChange={(event) => onFilterChange(event.target.value)}
                placeholder={`Filter ${title.toLowerCase()}`}
                className="h-8 pl-7 text-xs"
              />
            </div>
          )}
          {count > PALETTE_FILTER_THRESHOLD && query && matchCount === 0 && (
            <p className="px-1 text-xs text-muted-foreground">No {title.toLowerCase()} match “{query}”.</p>
          )}
          <div className="space-y-1">{children}</div>
        </>
      )}
    </div>
  );
}

interface SidebarProps {
  className?: string;
  onDragStart: (event: React.DragEvent, nodeType: DragNodeType) => void;
  /** Keyboard path: add the item to the canvas at a free position. */
  onAddNode?: (nodeType: DragNodeType) => void;
  activeTab: string;
  onTabChange: (value: string) => void;
  onBlankPipeline?: () => void;
  onSavePipeline?: () => void;
  pipelineOverview?: PipelineOverview;
  activeVersionUid?: string;
  onOverviewUpdated?: (overview: PipelineOverviewUpdate) => void;
  activeChatbotConfig?: ChatbotConfig;
  workspaceResetKey?: number;
  getCurrentPipelineGraph?: () => unknown;
  currentPipelineName?: string;
  currentPipelineDescription?: string;
  onGenerateRuntimeCode?: () => void;
  onImportRuntimePackages?: () => void;
}

type DragNodeType = {
  type: string;
  data: ReturnType<typeof createNodeDataFromDefinition> & {
    subpipeline?: Record<string, unknown>;
  };
};

type DockerfileGenerationResponse = {
  dockerfiles?: Array<{
    dockerfile_filename?: string;
    content?: string;
    flow_id?: string;
  }>;
  runtime_artifacts?: Array<{
    flow_id?: string;
    data_contract?: {
      inputs?: Array<Record<string, unknown>>;
    };
    files?: Array<{
      filename?: string;
      content?: string;
      content_type?: string;
    }>;
  }>;
  deployment_files?: DeploymentBundleFile[];
  input_files?: DeploymentBundleFile[];
  root_flow_ids?: string[];
};

type DeploymentValidationReport = {
  ok?: boolean;
  errors?: string[];
  argo?: { ok?: boolean; errors?: string[] } | null;
  dagster?: {
    ok?: boolean;
    errors?: string[];
    steps?: Array<{ ok?: boolean; output?: string }>;
  } | null;
};

type DeploymentRepairReport = {
  ok?: boolean;
  changed?: boolean;
  actions?: string[];
};

type DeploymentBundleGenerationResponse = {
  files?: DeploymentBundleFile[];
  manifest?: Record<string, unknown>;
  validation_report?: DeploymentValidationReport | null;
  repair_report?: DeploymentRepairReport | null;
  run?: PipelineRunResult | null;
};

type PipelineRunResult = {
  run_id?: string;
  status?: string;
  engine?: string;
  created_at?: string;
  package_manager?: string;
  outputs?: Array<{ path?: string; filename?: string; size_bytes?: number }>;
};


type PipelineOverviewResponse = {
  version?: string;
  description?: string;
  active_version_uid?: string;
  created_at?: string;
  updated_at?: string;
};

const errorToMessage = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;

const formatOverviewTimestamp = (value?: string) => {
  if (!value) return 'Never';
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? value : parsed.toLocaleString();
};

const deploymentFailureMessage = (
  payload: Record<string, unknown>,
  fallback: string,
) => {
  const report = payload.validation_report as DeploymentValidationReport | undefined;
  const messages = [
    ...(Array.isArray(report?.errors) ? report.errors : []),
    ...(Array.isArray(report?.dagster?.errors) ? report.dagster.errors : []),
    ...(Array.isArray(report?.argo?.errors) ? report.argo.errors : []),
  ];
  const failedStep = [...(report?.dagster?.steps || [])]
    .reverse()
    .find((step) => step.ok === false);
  const diagnostic = String(failedStep?.output || "")
    .split("\n")
    .map((line) => line.trim())
    .reverse()
    .find((line) => /(?:FileNotFoundError|ValueError|RuntimeError):/.test(line));
  if (diagnostic) messages.push(diagnostic);
  if (messages.length === 0 && typeof payload.error === "string") {
    messages.push(payload.error);
  }
  return Array.from(new Set(messages.filter(Boolean))).slice(0, 4).join(" ") || fallback;
};

type RuntimeArtifactDownload = { name: string; url: string };
type YamlDownload = { name: string; url: string };
type DeploymentBundleDownload = { name: string; url: string; target: "argo" | "dagster" };
const groupRuntimeArtifactDownloads = (downloads: RuntimeArtifactDownload[]) => {
  const groups = new Map<string, {
    label: string;
    downloads: Array<RuntimeArtifactDownload & { displayName: string }>;
  }>();

  downloads.forEach((download) => {
    const [scope, nodeSlug, ...filenameParts] = download.name.split("__");
    const isNodeFile = scope === "nodes" && Boolean(nodeSlug) && filenameParts.length > 0;
    const key = isNodeFile ? `${scope}__${nodeSlug}` : "other";
    const label = isNodeFile
      ? nodeSlug
          .replace(/^node-\d+-/, "")
          .split("-")
          .filter(Boolean)
          .map((word) => `${word.charAt(0).toUpperCase()}${word.slice(1)}`)
          .join(" ")
      : "Other files";
    const group = groups.get(key) || { label, downloads: [] };
    group.downloads.push({
      ...download,
      displayName: isNodeFile ? filenameParts.join("__") : download.name,
    });
    groups.set(key, group);
  });

  return Array.from(groups.entries()).map(([key, group]) => ({ key, ...group }));
};

const FAMILY_LABELS: Record<string, string> = {
  sources: "Sources",
  tasks: "Tasks",
  destinations: "Destinations",
  flow: "Flow",
  subpipeline: "Subpipeline",
};

export function Sidebar({
  className,
  onDragStart,
  onAddNode,
  activeTab,
  onTabChange,
  onBlankPipeline,
  onSavePipeline,
  pipelineOverview,
  activeVersionUid,
  onOverviewUpdated,
  activeChatbotConfig,
  workspaceResetKey = 0,
  getCurrentPipelineGraph,
  currentPipelineName,
  currentPipelineDescription,
  onGenerateRuntimeCode,
  onImportRuntimePackages,
}: SidebarProps) {
  // Keep fetched metadata tied to the version it describes.
  const overviewContext = `${workspaceResetKey}:${activeVersionUid}`;
  const [overviewData, setOverviewData] = useState<(Partial<PipelineOverview> & { context: string }) | null>(null);
  const [overviewError, setOverviewError] = useState<string>("");
  const [isLoadingOverview, setIsLoadingOverview] = useState(false);
  const [overviewVersionDraft, setOverviewVersionDraft] = useState("");
  const [overviewDescriptionDraft, setOverviewDescriptionDraft] = useState("");
  const [isSavingOverview, setIsSavingOverview] = useState(false);
  const [overviewSaveError, setOverviewSaveError] = useState("");
  const graphRevision = useSyncExternalStore(subscribePersistence, getGraphRevision);
  // Read out by screen readers after a step is added from the library.
  const [addAnnouncement, setAddAnnouncement] = useState({ text: "", id: 0 });
  const addFromLibrary = onAddNode
    ? (name: string, nodeType: DragNodeType) => {
        onAddNode(nodeType);
        setAddAnnouncement((current) => ({ text: `${name} added to the canvas.`, id: current.id + 1 }));
      }
    : undefined;
  const previousOverview = useRef({ context: "", version: "", description: "" });

  // --- Deployment artifact state
  const [isGeneratingDeployment, setIsGeneratingDeployment] = useState(false);
  const [isDownloadingCode, setIsDownloadingCode] = useState(false);
  const [codeDownloadError, setCodeDownloadError] = useState('');
  const downloadCodeZip = async () => {
    setIsDownloadingCode(true);
    setCodeDownloadError('');
    const epoch = persistenceEpoch();
    try {
      if (getPersistenceState().pending || getPersistenceState().error) {
        throw new Error('Wait for your changes to finish saving before downloading code.');
      }
      const response = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/task-packages/download`);
      if (!response.ok) { const error = await response.json(); throw new Error(error.details || error.error); }
      const blob = await response.blob();
      if (epoch !== persistenceEpoch()) throw new Error('The workspace changed. Try downloading again.');
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'pipeline-code.zip';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setCodeDownloadError(error instanceof Error ? error.message : 'Could not download code ZIP.');
    } finally {
      setIsDownloadingCode(false);
    }
  };
  const [runtimeArtifactDownloads, setRuntimeArtifactDownloads] = useState<RuntimeArtifactDownload[]>([]);
  const [yamlDownload, setYamlDownload] = useState<YamlDownload | null>(null);
  const [deploymentBundleDownload, setDeploymentBundleDownload] = useState<DeploymentBundleDownload | null>(null);
  const [deploymentError, setDeploymentError] = useState<string>("");
  const [deploymentValidationReport, setDeploymentValidationReport] = useState<DeploymentValidationReport | null>(null);
  const [deploymentRepairReport, setDeploymentRepairReport] = useState<DeploymentRepairReport | null>(null);
  const [pipelineRunResult, setPipelineRunResult] = useState<PipelineRunResult | null>(null);
  const [nodeDefinitions, setNodeDefinitions] = useState<NodeDefinition[]>(
    getFallbackNodeDefinitions,
  );
  const [reusablePipelines, setReusablePipelines] = useState<ReusablePipelineSummary[]>([]);
  const [reusablePipelineError, setReusablePipelineError] = useState("");
  const [reusablePipelineToView, setReusablePipelineToView] = useState<ReusablePipelineSummary | null>(null);
  const [isReusablePipelineManagerOpen, setIsReusablePipelineManagerOpen] = useState(false);

  const pluginRegistry = usePluginRegistry();
  const [isPluginManagerOpen, setIsPluginManagerOpen] = useState(false);
  const [isPluginListOpen, setIsPluginListOpen] = useState(true);
  const [isReusableListOpen, setIsReusableListOpen] = useState(true);
  const [reusableFilter, setReusableFilter] = useState("");
  const [pluginFilter, setPluginFilter] = useState("");
  // Ignore a leftover filter once the group is short enough to hide the box.
  const pluginQuery = pluginRegistry.plugins.length > PALETTE_FILTER_THRESHOLD ? pluginFilter.trim().toLowerCase() : "";
  const visiblePlugins = pluginQuery
    ? pluginRegistry.plugins.filter((plugin) =>
        [plugin.name, plugin.description, plugin.publisher, plugin.step_type]
          .some((value) => value?.toLowerCase().includes(pluginQuery)))
    : pluginRegistry.plugins;

  const refreshReusablePipelineCatalog = async () => {
    const pipelines = await fetchReusablePipelines();
    setReusablePipelines(pipelines);
    setReusablePipelineError("");
    return pipelines;
  };

  useEffect(() => {
    let cancelled = false;
    fetchNodeDefinitions()
      .then((definitions) => {
        if (cancelled) return;
        setNodeDefinitions(definitions);
      })
      .catch((error) => {
        if (cancelled) return;
        console.warn("[Sidebar.tsx] Using fallback node definitions:", error);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setReusablePipelineToView(null);
    setIsReusablePipelineManagerOpen(false);
    const loadCatalog = () => {
      fetchReusablePipelines()
        .then((pipelines) => {
          if (cancelled) return;
          setReusablePipelines(pipelines);
          setReusablePipelineError("");
        })
        .catch((error) => {
          if (cancelled) return;
          setReusablePipelineError(error instanceof Error ? error.message : "Could not load reusable pipelines.");
        });
    };
    loadCatalog();
    window.addEventListener(REUSABLE_PIPELINE_CATALOG_CHANGED_EVENT, loadCatalog);
    return () => {
      cancelled = true;
      window.removeEventListener(REUSABLE_PIPELINE_CATALOG_CHANGED_EVENT, loadCatalog);
    };
  }, [workspaceResetKey]);

  // Cleanup blob URLs on unmount
  useEffect(() => {
    return () => {
      runtimeArtifactDownloads.forEach((d) => URL.revokeObjectURL(d.url));
      if (yamlDownload?.url) URL.revokeObjectURL(yamlDownload.url);
      if (deploymentBundleDownload?.url) URL.revokeObjectURL(deploymentBundleDownload.url);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const clearRuntimeArtifactDownloads = () => {
    setRuntimeArtifactDownloads((prev) => {
      prev.forEach((download) => URL.revokeObjectURL(download.url));
      return [];
    });
  };

  const clearYamlDownload = () => {
    setYamlDownload((prev) => {
      if (prev?.url) URL.revokeObjectURL(prev.url);
      return null;
    });
  };

  const clearDeploymentBundleDownload = () => {
    setDeploymentBundleDownload((prev) => {
      if (prev?.url) URL.revokeObjectURL(prev.url);
      return null;
    });
  };

  useEffect(() => {
    clearRuntimeArtifactDownloads();
    clearYamlDownload();
    clearDeploymentBundleDownload();
    setDeploymentError("");
    setDeploymentValidationReport(null);
    setDeploymentRepairReport(null);
    setPipelineRunResult(null);
    // The reset key changes only after a confirmed workspace-wide clear.
  }, [workspaceResetKey]);

  const prepareDeploymentRuntime = async (): Promise<DockerfileGenerationResponse> => {
    const genRes = await apiFetch(`${INLUMEN_API_URL}/agentic_generate_dockerfiles`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        // Both exporters require reviewed/generated runtime code. Deployment build
        // definitions are derived deterministically on the backend.
        require_attached_runtime: true,
      }),
    });

    if (!genRes.ok) {
      const payload = await genRes.json().catch(async () => ({
        error: await genRes.text().catch(() => ""),
      }));
      throw new Error(
        String(payload?.error || "").trim()
        || `Could not prepare deployment files (${genRes.status})`,
      );
    }

    return await genRes.json(); // expected: { dockerfiles: [{dockerfile_filename, content}, ...] }
  };

  const generateDeploymentBundle = async (
    dockerfileJson: DockerfileGenerationResponse,
    target: "argo" | "dagster",
  ): Promise<DeploymentBundleGenerationResponse> => {
    const bundleRes = await apiFetch(`${INLUMEN_API_URL}/agentic_generate_deployment_bundle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(
        target === "dagster"
          ? buildDagsterBundleRequest(dockerfileJson)
          : buildArgoBundleRequest(dockerfileJson),
      ),
    });

    if (!bundleRes.ok) {
      const payload = await bundleRes.json().catch(() => ({}));
      throw new Error(deploymentFailureMessage(
        payload,
        `Failed to generate deployment bundle (${bundleRes.status}).`,
      ));
    }

    return await bundleRes.json();
  };

  // Refresh after committed edits as well as when opening Overview.
  const fetchPipelineOverview = async (): Promise<PipelineOverviewResponse> => {
    const res = await apiFetch(`${INLUMEN_API_URL}/api/pipeline/overview`, { method: "GET" });
    if (!res.ok) {
      const errText = await res.text().catch(() => "");
      throw new Error(`Failed to fetch overview: ${res.status} ${res.statusText} ${errText}`);
    }
    return await res.json(); // expected: { version, description, active_version_uid, created_at, updated_at }
  };

  useEffect(() => {
    if (activeTab !== "overview") return;
    let isCancelled = false;
    (async () => {
      try {
        setOverviewError("");
        setIsLoadingOverview(true);
        const data = await fetchPipelineOverview();
        if (isCancelled) return;
        setOverviewData({
          context: overviewContext,
          version: data?.version ?? "",
          description: data?.description ?? "",
          createdAt: data?.created_at ?? "",
          lastUpdate: data?.updated_at ?? "",
        });
        onOverviewUpdated?.({
          version: data?.version ?? "",
          description: data?.description ?? "",
          activeVersionUid: data?.active_version_uid,
          updatedAt: data?.updated_at ?? null,
          createdAt: data?.created_at ?? null,
        });
      } catch (e: unknown) {
        if (isCancelled) return;
        console.error("[Sidebar.tsx] Overview fetch error:", e);
        setOverviewError(errorToMessage(e, "Failed to fetch overview."));
      } finally {
        if (!isCancelled) setIsLoadingOverview(false);
      }
    })();
    return () => {
      isCancelled = true;
    };
  }, [activeTab, onOverviewUpdated, graphRevision, overviewContext]);

  const handleGenerateDeploymentArtifact = async (target: "argo" | "dagster") => {
    try {
      setDeploymentError("");
      setDeploymentValidationReport(null);
      setDeploymentRepairReport(null);
      setPipelineRunResult(null);
      setIsGeneratingDeployment(true);
      clearRuntimeArtifactDownloads();
      if (target === "argo") clearYamlDownload();
      clearDeploymentBundleDownload();

      const dockerfile_json = await prepareDeploymentRuntime();

      const dockerfiles = dockerfile_json?.dockerfiles ?? [];
      if (!Array.isArray(dockerfiles) || dockerfiles.length === 0) {
        throw new Error("No deterministic deployment build definitions were generated.");
      }

      const runtimeLinks = (dockerfile_json.runtime_artifacts ?? []).flatMap((artifact) =>
        (artifact.files ?? [])
          .filter((file) => file.filename && !file.filename.startsWith("Dockerfile."))
          .map((file) => {
            const blob = new Blob([file.content ?? ""], {
              type: file.content_type || "text/plain;charset=utf-8",
            });
            return {
              name: `${artifact.flow_id ?? "node"}-${file.filename}`,
              url: URL.createObjectURL(blob),
            };
          }),
      );
      const bundle = await generateDeploymentBundle(dockerfile_json, target);
      const bundledFiles = Array.isArray(bundle.files) ? bundle.files : [];
      if (bundledFiles.length === 0) {
        throw new Error("Deployment bundle response did not include files.");
      }
      const deploymentRuntimeLinks = bundledFiles
        .filter((file) => file.role !== "dockerfile" && file.filename && file.path?.startsWith("nodes/"))
        .map((file, index) => {
          const blobContent = file.encoding === "base64"
            ? Uint8Array.from(atob(file.content ?? ""), (character) => character.charCodeAt(0))
            : file.content ?? "";
          const blob = new Blob([blobContent], {
            type: file.content_type || "text/plain;charset=utf-8",
          });
          return {
            name: safeZipPath(file, index).replace(/\//g, "__"),
            url: URL.createObjectURL(blob),
          };
        });
      const argoWorkflowFile = bundledFiles.find((file) => file.path === "argo/workflow.yaml");

      const yamlDownloadLink = target === "argo" && argoWorkflowFile
        ? {
            name: argoWorkflowFile.filename || "workflow.yaml",
            url: URL.createObjectURL(new Blob([argoWorkflowFile.content ?? ""], { type: "application/x-yaml;charset=utf-8" })),
          }
        : null;
      // Both targets download the whole bundle: inLUMEN's job ends at the zip.
      const bundleUrl = URL.createObjectURL(await buildDeploymentZip(bundledFiles));

      setRuntimeArtifactDownloads(deploymentRuntimeLinks.length > 0 ? deploymentRuntimeLinks : runtimeLinks);
      if (target === "argo") setYamlDownload(yamlDownloadLink);
      setDeploymentValidationReport(bundle.validation_report || null);
      setDeploymentRepairReport(bundle.repair_report || null);
      setPipelineRunResult(bundle.run || null);
      setDeploymentBundleDownload({
        name: `inlumen-${target}-bundle-${Date.now()}.zip`,
        url: bundleUrl,
        target,
      });
    } catch (e: unknown) {
      clearRuntimeArtifactDownloads();
      if (target === "argo") clearYamlDownload();
      clearDeploymentBundleDownload();
      setDeploymentValidationReport(null);
      setDeploymentRepairReport(null);
      setPipelineRunResult(null);
      console.error("[Sidebar.tsx] Generate deployment artifacts error:", e);
      setDeploymentError(errorToMessage(e, "Failed to generate deployment artifacts."));
    } finally {
      setIsGeneratingDeployment(false);
    }
  };

  // Choose fetched overview first, fall back to prop if still pass it in
  const overview = {
    ...pipelineOverview,
    ...(overviewData?.context === overviewContext ? overviewData : {}),
  } as PipelineOverview;
  const isMainVersion = activeVersionUid === MAIN_PIPELINE_VERSION_UID;
  const runtimeArtifactGroups = groupRuntimeArtifactDownloads(runtimeArtifactDownloads);

  useEffect(() => {
    const context = overviewContext;
    const previous = previousOverview.current;
    const version = overview?.version ?? "";
    const description = overview?.description ?? "";
    // A response may arrive while the user types. Only replace untouched fields.
    setOverviewVersionDraft(current => previous.context !== context || current === previous.version ? version : current);
    setOverviewDescriptionDraft(current => previous.context !== context || current === previous.description ? description : current);
    previousOverview.current = { context, version, description };
  }, [overview?.description, overview?.version, overviewContext]);

  const handleOverviewMetadataSave = async () => {
    const nextVersion = isMainVersion
      ? "Main"
      : overviewVersionDraft.trim() || overview?.version || "Main";
    const nextDescription = overviewDescriptionDraft.trim();
    const currentVersion = overview?.version || "";
    const currentDescription = overview?.description || "";

    if (nextVersion === currentVersion && nextDescription === currentDescription) return;

    try {
      setOverviewSaveError("");
      setIsSavingOverview(true);
      const saved = await updatePipelineOverviewMetadata({
        version: nextVersion,
        description: nextDescription,
        activeVersionUid,
      });
      const savedVersion = saved.version ?? nextVersion;
      const savedDescription = saved.description ?? nextDescription;
      setOverviewVersionDraft(savedVersion);
      setOverviewDescriptionDraft(savedDescription);
      setOverviewData((current) => ({
        context: overviewContext,
        version: savedVersion,
        description: savedDescription,
        lastUpdate: saved.updated_at ?? (current?.context === overviewContext ? current.lastUpdate : "") ?? "",
        createdAt: saved.created_at ?? (current?.context === overviewContext ? current.createdAt : "") ?? "",
      }));
      onOverviewUpdated?.({
        version: savedVersion,
        description: savedDescription,
        activeVersionUid: saved.active_version_uid,
        updatedAt: saved.updated_at ?? null,
        createdAt: saved.created_at ?? null,
      });
    } catch (e: unknown) {
      console.error("[Sidebar.tsx] Overview save error:", e);
      setOverviewSaveError(errorToMessage(e, "Failed to save overview."));
      setOverviewVersionDraft(currentVersion);
      setOverviewDescriptionDraft(currentDescription);
    } finally {
      setIsSavingOverview(false);
    }
  };

  const reusableQuery = reusablePipelines.length > PALETTE_FILTER_THRESHOLD ? reusableFilter.trim().toLowerCase() : "";
  const visibleReusablePipelines = reusableQuery
    ? reusablePipelines.filter((pipeline) =>
        [pipeline.name, pipeline.description]
          .some((value) => value?.toLowerCase().includes(reusableQuery)))
    : reusablePipelines;

  return (
    <>
    <div data-tour="library" className={cn("flex w-64 min-w-0 flex-col overflow-hidden border-r border-border bg-card", className)}>
      <div aria-live="polite" role="status" className="sr-only" data-testid="library-announcement">
        {/* A new node on each addition, so that the same text is read again. */}
        <span key={addAnnouncement.id}>{addAnnouncement.text}</span>
      </div>
      <Tabs value={activeTab} onValueChange={onTabChange} className="w-full">
        <TabsList className="grid h-12 w-full grid-cols-3 rounded-none border-b border-border p-1">
          <TabsTrigger value="lab" aria-controls="library-tab-panel" className="min-w-0 gap-1 px-1.5 text-xs">
            <Beaker className="h-3.5 w-3.5 shrink-0" />
            Lab
          </TabsTrigger>
          <TabsTrigger value="overview" aria-controls="library-tab-panel" className="min-w-0 gap-1 px-1.5 text-xs">
            <BarChart3 className="h-3.5 w-3.5 shrink-0" />
            <span className="truncate">Overview</span>
          </TabsTrigger>
          <TabsTrigger value="simulate" data-tour="run-tab" aria-controls="library-tab-panel" className="min-w-0 gap-1 px-1.5 text-xs">
            <PlayCircle className="h-3.5 w-3.5 shrink-0" />
            Run
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {/* The tab content is outside <Tabs>, so the triggers point to this one panel. */}
      <ScrollArea id="library-tab-panel" role="tabpanel" aria-label={activeTab === "simulate" ? "Run" : activeTab === "overview" ? "Overview" : "Lab"} className="min-w-0 flex-1 px-3">
        {activeTab === "lab" && (
          <div className="py-4 space-y-6">
            <div>
              <h3 className="text-sm font-medium mb-3 flex items-center gap-2">
                <Plus className="w-4 h-4" />
                Pipeline Components
              </h3>
              <div className="space-y-5">
                {groupNodeDefinitions(nodeDefinitions.filter((definition) => definition.base_type !== "subpipeline")).map(([family, definitions]) => (
                  <div key={family} className="space-y-2">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      {FAMILY_LABELS[family] ?? family}
                    </p>
                    {definitions.map((definition) => {
                      const colorClasses = getNodeDefinitionColorClasses(definition.palette.color);
                      return (
                        <div
                          key={definition.id}
                          {...libraryItemKeyboardProps(definition.palette.label, addFromLibrary && (() => addFromLibrary(definition.palette.label, {
                            type: 'custom',
                            data: createNodeDataFromDefinition(definition),
                          })))}
                          draggable
                          onDragStart={(event) =>
                            onDragStart(event, {
                              type: 'custom',
                              data: createNodeDataFromDefinition(definition),
                            })
                          }
                          className="flex items-start gap-3 p-2.5 rounded-md border border-border cursor-move hover:bg-muted/50 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          <div className={cn("p-1.5 rounded-md", colorClasses.split(' ')[0])}>
                            {getNodeDefinitionIcon(definition.palette.icon)}
                          </div>
                          <div>
                            <h4 className="text-sm font-medium">{definition.palette.label}</h4>
                            <p className="text-xs text-muted-foreground mt-0.5">
                              {definition.palette.description}
                            </p>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ))}
                <PaletteGroup
                  title="Plugins"
                  count={pluginRegistry.plugins.length}
                  open={isPluginListOpen}
                  onOpenChange={setIsPluginListOpen}
                  actionLabel={pluginRegistry.canManage ? "Manage" : "View"}
                  onAction={() => setIsPluginManagerOpen(true)}
                  filter={pluginFilter}
                  onFilterChange={setPluginFilter}
                  matchCount={visiblePlugins.length}
                >
                  {pluginRegistry.error && (
                    <p className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2 text-xs text-amber-700 dark:text-amber-300">
                      {pluginRegistry.error}
                    </p>
                  )}
                  {pluginRegistry.loaded && pluginRegistry.plugins.length === 0 && !pluginRegistry.error && (
                    <p className="rounded-md border border-dashed p-3 text-xs text-muted-foreground">
                      No plugins available. Plugins add third-party tools with a REST API as pipeline steps.
                    </p>
                  )}
                  {visiblePlugins.map((plugin) => {
                    const definition = nodeDefinitions.find(
                      (item) => item.base_type === plugin.step_type,
                    );
                    if (!definition) return null;
                    const template = pluginToTemplate(plugin);
                    return (
                      <div
                        key={plugin.id}
                        {...libraryItemKeyboardProps(`plugin ${plugin.name}`, addFromLibrary && (() => addFromLibrary(plugin.name, {
                          type: "custom",
                          data: createNodeDataFromPluginTemplate(definition, template),
                        })))}
                        draggable
                        title={plugin.description}
                        onDragStart={(event) =>
                          onDragStart(event, {
                            type: "custom",
                            data: createNodeDataFromPluginTemplate(definition, template),
                          })
                        }
                        className="flex items-center gap-2 rounded-md border border-violet-400/25 px-2 py-1.5 cursor-move transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        <Puzzle className="h-3.5 w-3.5 shrink-0 text-violet-600 dark:text-violet-300" />
                        <h4 className="min-w-0 flex-1 truncate text-sm font-normal">{plugin.name}</h4>
                        <span className="shrink-0 rounded border border-border px-1 text-[10px] text-muted-foreground">
                          {plugin.step_type.charAt(0).toUpperCase() + plugin.step_type.slice(1)}
                        </span>
                      </div>
                    );
                  })}
                </PaletteGroup>
                <PaletteGroup
                  title="Reusable pipelines"
                  count={reusablePipelines.length}
                  open={isReusableListOpen}
                  onOpenChange={setIsReusableListOpen}
                  actionLabel="Manage"
                  onAction={() => setIsReusablePipelineManagerOpen(true)}
                  filter={reusableFilter}
                  onFilterChange={setReusableFilter}
                  matchCount={visibleReusablePipelines.length}
                >
                  {reusablePipelineError && (
                    <p className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2 text-xs text-amber-700 dark:text-amber-300">
                      {reusablePipelineError}
                    </p>
                  )}
                  {reusablePipelines.length === 0 && !reusablePipelineError && (
                    <div className="space-y-2 rounded-md border border-dashed p-3 text-xs text-muted-foreground">
                      <p>No reusable pipelines yet.</p>
                      <p>Build a pipeline with Source and Destination boundaries on the canvas, then save it for reuse. Saved pipelines can be dragged from here into another pipeline.</p>
                      <Button type="button" variant="outline" size="sm" onClick={() => setIsReusablePipelineManagerOpen(true)}>
                        Save a pipeline for reuse
                      </Button>
                    </div>
                  )}
                  {visibleReusablePipelines.map((pipeline) => {
                        const definition = {
                      label: pipeline.name,
                      description: pipeline.description || "Reusable pipeline",
                      type: "subpipeline" as const,
                      definition_id: "core.subpipeline",
                      definition_version: 1,
                      implementation: {},
                      template_label: "Subpipeline",
                      template: { id: "core.subpipeline", name: "Subpipeline" },
                      ports: publicPortsForSubpipeline({ interface: pipeline.interface }),
                      param: {},
                      configuration_status: "valid" as const,
                      subpipeline: {
                        version: 2,
                        reference: {
                          pipeline_uid: pipeline.uid,
                          pipeline_name: pipeline.name,
                        },
                        interface: pipeline.interface,
                        expanded: false,
                      },
                    };
                    return (
                      <div
                        key={pipeline.uid}
                        draggable={!pipeline.unavailable_reason}
                        title={pipeline.unavailable_reason || pipeline.description || undefined}
                        onDragStart={(event) => {
                          if (pipeline.unavailable_reason) { event.preventDefault(); return; }
                          onDragStart(event, { type: "custom", data: definition });
                        }}
                        className={cn("rounded-md border border-cyan-400/20 px-2 py-1 transition-colors", pipeline.unavailable_reason ? "opacity-60" : "cursor-move hover:bg-muted/50")}
                      >
                        <div className="flex items-center gap-2">
                          <LayoutGrid className="h-3.5 w-3.5 shrink-0 text-cyan-600 dark:text-cyan-300" />
                          <h4 className="min-w-0 flex-1 truncate text-sm font-normal">{pipeline.name}</h4>
                          <span className="shrink-0 text-[10px] text-muted-foreground">
                            {pipeline.interface.inputs.length} in / {pipeline.interface.outputs.length} out
                          </span>
                          {addFromLibrary && !pipeline.unavailable_reason && (
                            // The row holds a second button, so the keyboard path is its own button.
                            <Button type="button" variant="ghost" size="icon" className="h-6 w-6 shrink-0" draggable={false}
                              aria-label={`Add reusable pipeline ${pipeline.name} to the canvas`}
                              onDragStart={(event) => { event.preventDefault(); event.stopPropagation(); }}
                              onClick={() => addFromLibrary(pipeline.name, { type: "custom", data: definition })}>
                              <Plus className="h-3.5 w-3.5" />
                            </Button>
                          )}
                          <Button type="button" variant="ghost" size="icon" className="h-6 w-6 shrink-0" draggable={false}
                            aria-label="View pipeline"
                            onDragStart={(event) => { event.preventDefault(); event.stopPropagation(); }}
                            onClick={() => setReusablePipelineToView(pipeline)}>
                            <Eye className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                        {pipeline.unavailable_reason && <p className="mt-0.5 text-xs text-destructive">{pipeline.unavailable_reason}</p>}
                      </div>
                    );
                  })}
                </PaletteGroup>
              </div>
            </div>
          </div>
        )}

        {activeTab === "overview" && (
          <div className="py-4 space-y-4">
            <div>
              <h3 className="text-sm font-medium mb-3 flex items-center gap-2">
                <BarChart3 className="w-4 h-4" />
                Pipeline Overview
              </h3>

              {isLoadingOverview && (
                <div className="text-xs text-muted-foreground mb-2">Refreshing overview…</div>
              )}
              {overviewError && (
                <div className="text-xs text-red-400 mb-2">{overviewError}</div>
              )}
              {overviewSaveError && (
                <div className="text-xs text-red-400 mb-2">{overviewSaveError}</div>
              )}
              {isSavingOverview && (
                <div className="text-xs text-muted-foreground mb-2">Saving overview...</div>
              )}

              <div className="space-y-3">
                <div className="p-3 rounded-lg border border-border bg-muted/30">
                  <div className="flex items-center gap-2 text-muted-foreground mb-1">
                    <Hash className="w-3.5 h-3.5" />
                    <span className="text-xs font-medium">Pipeline Version</span>
                  </div>
                  <Input
                    aria-label="Pipeline version"
                    value={overviewVersionDraft}
                    disabled={isSavingOverview || isMainVersion}
                    onChange={(event) => setOverviewVersionDraft(event.target.value)}
                    onBlur={() => { void handleOverviewMetadataSave(); }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.currentTarget.blur();
                      }
                    }}
                    placeholder="Main"
                    className="h-8 px-2 text-sm font-semibold"
                  />
                </div>

                <div className="p-3 rounded-lg border border-border bg-muted/30">
                  <div className="flex items-center gap-2 text-muted-foreground mb-1">
                    <FileText className="w-3.5 h-3.5" />
                    <span className="text-xs font-medium">Pipeline Description</span>
                  </div>
                  <Textarea
                    aria-label="Pipeline description"
                    value={overviewDescriptionDraft}
                    disabled={isSavingOverview}
                    onChange={(event) => setOverviewDescriptionDraft(event.target.value)}
                    onBlur={() => { void handleOverviewMetadataSave(); }}
                    placeholder="None"
                    className="min-h-[76px] resize-none px-2 py-2 text-sm font-medium"
                  />
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div className="min-w-0 rounded-lg border border-border bg-muted/30 p-3">
                    <div className="mb-1 flex items-center gap-2 text-muted-foreground">
                      <LayoutGrid className="h-3.5 w-3.5" />
                      <span className="truncate text-xs font-medium">Steps</span>
                    </div>
                    <p className="text-lg font-semibold">{overview?.stepCount ?? 0}</p>
                  </div>
                  <div className="min-w-0 rounded-lg border border-border bg-muted/30 p-3">
                    <div className="mb-1 flex items-center gap-2 text-muted-foreground">
                      <Paperclip className="h-3.5 w-3.5" />
                      <span className="truncate text-xs font-medium">Files</span>
                    </div>
                    <p className="text-lg font-semibold">{overview?.fileCount ?? 0}</p>
                  </div>
                </div>

                <div className="rounded-lg border border-border bg-muted/30 p-3">
                  <div className="grid gap-2 text-xs sm:grid-cols-2">
                    <div className="min-w-0">
                      <div className="mb-1 flex items-center gap-1.5 text-muted-foreground">
                        <Calendar className="h-3.5 w-3.5 shrink-0" />
                        <span>Updated</span>
                      </div>
                      <p className="wrap-break-word font-medium">{formatOverviewTimestamp(overview?.lastUpdate)}</p>
                    </div>
                    <div className="min-w-0">
                      <div className="mb-1 flex items-center gap-1.5 text-muted-foreground">
                        <Calendar className="h-3.5 w-3.5 shrink-0" />
                        <span>Created</span>
                      </div>
                      <p className="wrap-break-word font-medium">{formatOverviewTimestamp(overview?.createdAt)}</p>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}

        {activeTab === "simulate" && (
          <div className="w-full min-w-0 max-w-full space-y-4 overflow-hidden py-4">
            <div className="min-w-0 overflow-hidden rounded-lg border border-border bg-muted/20 p-3">
              <div className="flex items-center gap-2">
                <Wand2 className="h-4 w-4 text-violet-400" />
                <h3 className="text-sm font-medium">Runtime code</h3>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                Generate code here, or upload code you created elsewhere.
              </p>
              <div className="mt-3 space-y-2">
                <Button
                  className="h-9 w-full px-3 text-xs"
                  onClick={onGenerateRuntimeCode}
                  aria-label="Generate runtime code"
                  title="Generate runtime code"
                >
                  <Wand2 className="mr-1.5 h-3.5 w-3.5 shrink-0" />
                  <span>Generate code</span>
                </Button>
                <Button
                  variant="outline"
                  className="h-9 w-full px-3 text-xs"
                  onClick={onImportRuntimePackages}
                  aria-label="Upload code ZIP"
                  title="Upload code from a ZIP archive"
                >
                  <PackageOpen className="mr-1.5 h-3.5 w-3.5 shrink-0" />
                  <span>Upload code ZIP</span>
                </Button>
                <Button
                  variant="outline"
                  className="h-9 w-full px-3 text-xs"
                  onClick={() => { void downloadCodeZip(); }}
                  disabled={isDownloadingCode}
                  aria-label="Download code ZIP"
                >
                  <Download className="mr-1.5 h-3.5 w-3.5 shrink-0" />
                  <span>{isDownloadingCode ? 'Downloading…' : 'Download code ZIP'}</span>
                </Button>
                {codeDownloadError && <p role="alert" className="text-xs text-destructive">{codeDownloadError}</p>}
              </div>
            </div>
            <PipelineRunPanel key={`pipeline-runs-${workspaceResetKey}`} />
            <div className="min-w-0 overflow-hidden rounded-lg border border-border p-3">
              <h3 className="text-sm font-medium mb-2">Build deployment artifacts</h3>
              <p className="text-xs text-muted-foreground mb-3">
                Export Dagster and Argo independently from the same pipeline contract. Each export is a
                self-contained bundle you build and run outside inLUMEN.
              </p>

              <div className="space-y-2">
                <Button
                  className="h-auto min-h-10 w-full whitespace-normal px-3 py-2 text-center leading-snug"
                  onClick={() => { void handleGenerateDeploymentArtifact("dagster"); }}
                  disabled={isGeneratingDeployment}
                >
                  {isGeneratingDeployment ? "Generating..." : "Build Dagster bundle"}
                </Button>
                <Button
                  variant="outline"
                  className="h-auto min-h-10 w-full whitespace-normal px-3 py-2 text-center leading-snug"
                  onClick={() => { void handleGenerateDeploymentArtifact("argo"); }}
                  disabled={isGeneratingDeployment}
                >
                  {isGeneratingDeployment ? "Generating..." : "Export Argo bundle"}
                </Button>
              </div>

              {deploymentError && (
                <div className="mt-3 text-xs text-red-400">
                  {deploymentError}
                </div>
              )}

              {deploymentValidationReport && (
                <div className="mt-3 rounded-md border border-border bg-muted/20 p-2 text-xs">
                  <div className="font-medium">
                    Validation {deploymentValidationReport.ok ? "passed" : "failed"}
                  </div>
                  {deploymentValidationReport.errors && deploymentValidationReport.errors.length > 0 && (
                    <div className="mt-1 text-red-400">
                      {deploymentValidationReport.errors.slice(0, 2).join(" ")}
                    </div>
                  )}
                </div>
              )}

              {pipelineRunResult && (
                <div className="mt-3 rounded-md border border-emerald-500/40 bg-emerald-500/10 p-2 text-xs">
                  <div className="font-medium text-emerald-300">
                    Bundle check {pipelineRunResult.status || "completed"}
                  </div>
                  <div className="mt-1 text-muted-foreground">
                    Run {String(pipelineRunResult.run_id || "").slice(0, 8)} · {pipelineRunResult.package_manager || "uv"} · {pipelineRunResult.outputs?.length || 0} output files
                  </div>
                </div>
              )}

              {deploymentRepairReport && (
                <div className="mt-3 rounded-md border border-border bg-muted/20 p-2 text-xs">
                  <div className="font-medium">
                    Repair {deploymentRepairReport.changed ? "applied" : "checked"}
                  </div>
                  {deploymentRepairReport.actions && deploymentRepairReport.actions.length > 0 && (
                    <div className="mt-1 text-muted-foreground">
                      {deploymentRepairReport.actions.slice(0, 2).join(" ")}
                    </div>
                  )}
                </div>
              )}

              {deploymentBundleDownload && (
                <div className="mt-4 min-w-0">
                  <div className="mb-2 text-xs font-medium">
                    {deploymentBundleDownload.target === "argo" ? "Argo bundle (.zip)" : "Dagster bundle (.zip)"}
                  </div>
                  <a
                    href={deploymentBundleDownload.url}
                    download={deploymentBundleDownload.name}
                    title={deploymentBundleDownload.name}
                    className="flex w-full min-w-0 items-center justify-center gap-2 overflow-hidden rounded-md border border-border bg-background px-2 py-2 text-xs font-medium hover:bg-muted"
                  >
                    <Download className="h-3.5 w-3.5 shrink-0" />
                    <span className="min-w-0 truncate">
                      {deploymentBundleDownload.target === "argo" ? "Download Argo bundle" : "Download Dagster bundle"}
                    </span>
                  </a>
                  {deploymentBundleDownload.target === "argo" && (
                    <p className="mt-2 text-xs text-muted-foreground">
                      README.md in the zip explains how to build the image and run the workflow on Argo Workflows.
                    </p>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    className="mt-2 h-auto w-full whitespace-normal px-2 py-1.5 text-xs"
                    onClick={clearDeploymentBundleDownload}
                  >
                    Remove bundle link
                  </Button>
                </div>
              )}

              {runtimeArtifactDownloads.length > 0 && (
                <details className="mt-3 min-w-0 rounded-md border border-border">
                  <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-2 py-2 text-xs font-medium [&::-webkit-details-marker]:hidden">
                    <span>Runtime files</span>
                    <span className="shrink-0 text-muted-foreground">{runtimeArtifactDownloads.length}</span>
                  </summary>
                  <div className="min-w-0 space-y-1 border-t border-border p-2">
                    {runtimeArtifactGroups.map((group) => (
                      <div key={group.key} className="min-w-0 rounded-md bg-muted/30 p-1.5">
                        <div className="truncate text-[10px] font-semibold uppercase tracking-wide text-muted-foreground" title={group.label}>
                          {group.label}
                        </div>
                        <div className="mt-1 min-w-0 space-y-1">
                          {group.downloads.map((download) => (
                            <a
                              key={download.url}
                              href={download.url}
                              download={download.name}
                              title={download.name}
                              className="flex min-w-0 items-center gap-2 overflow-hidden text-xs underline"
                            >
                              <Download className="h-3.5 w-3.5 shrink-0" />
                              <span className="min-w-0 truncate">{download.displayName}</span>
                            </a>
                          ))}
                        </div>
                      </div>
                    ))}
                    <Button
                      variant="outline"
                      size="sm"
                      className="mt-2 h-auto w-full whitespace-normal px-2 py-1.5 text-xs"
                      onClick={clearRuntimeArtifactDownloads}
                    >
                      Remove runtime links
                    </Button>
                  </div>
                </details>
              )}

              {yamlDownload && (
                <div className="mt-3 min-w-0">
                  <div className="mb-2 text-xs font-medium">Argo Workflow only (.yaml)</div>
                  <a
                    href={yamlDownload.url}
                    download={yamlDownload.name}
                    title={yamlDownload.name}
                    className="flex w-full min-w-0 items-center justify-center gap-2 overflow-hidden rounded-md border border-border bg-background px-2 py-2 text-xs font-medium hover:bg-muted"
                  >
                    <Download className="h-3.5 w-3.5 shrink-0" />
                    <span className="min-w-0 truncate">Download Argo Workflow YAML</span>
                  </a>
                  <Button
                    variant="outline"
                    size="sm"
                    className="mt-2 h-auto w-full whitespace-normal px-2 py-1.5 text-xs"
                    onClick={clearYamlDownload}
                  >
                    Remove Argo Workflow link
                  </Button>
                </div>
              )}
            </div>
          </div>
        )}
      </ScrollArea>
    </div>
    <ReusablePipelineViewerDialog
      key={`reusable-viewer-${workspaceResetKey}`}
      reference={reusablePipelineToView ? { pipeline_uid: reusablePipelineToView.uid, pipeline_name: reusablePipelineToView.name } : null}
      onClose={() => setReusablePipelineToView(null)}
    />
    <ReusablePipelineManagerDialog
      open={isReusablePipelineManagerOpen}
      pipelines={reusablePipelines}
      onOpenChange={setIsReusablePipelineManagerOpen}
      onRefresh={refreshReusablePipelineCatalog}
      getCurrentGraph={getCurrentPipelineGraph}
      currentPipelineName={currentPipelineName}
      currentPipelineDescription={currentPipelineDescription}
    />
    {isPluginManagerOpen && (
      <PluginManagerDialog open onOpenChange={setIsPluginManagerOpen} />
    )}
    </>
  );
}
