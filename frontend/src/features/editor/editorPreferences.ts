/**
 * Storage keys and readers for per-workspace editor preferences (panels, theme, graph preview).
 * Readers never throw: on missing or invalid data they return the defaults.
 * Does not write; the editor page saves the values under these keys.
 */
import { getWorkspaceStorage, type WorkspaceStorage } from '@/lib/workspaceStorage';
import { graphPreviewDefault, graphPreviewPreference } from '@/features/chat/graphPreviewPreference';

/** Workspace storage key for the JSON-encoded PanelPreferences. */
export const PANEL_STATE_KEY = "inlumen-panel-preferences";
/** Workspace storage key for the theme; the value is "light" or "dark". */
export const THEME_KEY = "inlumen-theme";
/** Workspace storage key for the user choice to review AI graph changes before they are applied ("true" or "false"). */
export const GRAPH_PREVIEW_KEY = "inlumen-preview-graph-changes";
/** Workspace storage key for the deployment default that was active when the user choice was saved. */
export const GRAPH_PREVIEW_DEFAULT_KEY = "inlumen-preview-graph-default";

/** Panel shown on the right side of the editor, or null when it is closed. */
export type RightPanel = 'inspector' | 'chat' | 'versions' | null;

/** Saved open/closed state of the editor side panels. */
export type PanelPreferences = {
  libraryOpen: boolean;
  rightPanel: RightPanel;
};

/** Panel state used when nothing valid is saved: library closed, no right panel. */
export const DEFAULT_PANEL_PREFERENCES: PanelPreferences = {
  libraryOpen: false,
  rightPanel: null,
};

/** Reads panel preferences from workspace storage, replacing unknown or invalid fields with defaults. */
export const readPanelPreferences = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()): PanelPreferences => {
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

/** True when the saved theme is "light"; false (dark) when unset, other, or storage fails. */
export const readSavedTheme = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return workspaceStorage.getItem(THEME_KEY) === "light";
  } catch {
    return false;
  }
};

/**
 * Whether AI graph changes should be shown for review before they are applied.
 * A changed deployment default overrides an older saved choice (see graphPreviewPreference).
 */
export const readGraphPreviewPreference = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return graphPreviewPreference(workspaceStorage.getItem(GRAPH_PREVIEW_KEY), workspaceStorage.getItem(GRAPH_PREVIEW_DEFAULT_KEY));
  } catch {
    return graphPreviewDefault();
  }
};
