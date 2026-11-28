import { getWorkspaceStorage, type WorkspaceStorage } from '@/lib/workspaceStorage';
import { graphPreviewDefault, graphPreviewPreference } from '@/features/chat/graphPreviewPreference';

export const PANEL_STATE_KEY = "inlumen-panel-preferences";
export const THEME_KEY = "inlumen-theme";
export const GRAPH_PREVIEW_KEY = "inlumen-preview-graph-changes";
export const GRAPH_PREVIEW_DEFAULT_KEY = "inlumen-preview-graph-default";

export type RightPanel = 'inspector' | 'chat' | 'versions' | null;

export type PanelPreferences = {
  libraryOpen: boolean;
  rightPanel: RightPanel;
};

export const DEFAULT_PANEL_PREFERENCES: PanelPreferences = {
  libraryOpen: false,
  rightPanel: null,
};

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

export const readSavedTheme = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return workspaceStorage.getItem(THEME_KEY) === "light";
  } catch {
    return false;
  }
};

export const readGraphPreviewPreference = (workspaceStorage: WorkspaceStorage = getWorkspaceStorage()) => {
  try {
    return graphPreviewPreference(workspaceStorage.getItem(GRAPH_PREVIEW_KEY), workspaceStorage.getItem(GRAPH_PREVIEW_DEFAULT_KEY));
  } catch {
    return graphPreviewDefault();
  }
};
