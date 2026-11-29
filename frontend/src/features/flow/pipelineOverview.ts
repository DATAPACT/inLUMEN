/**
 * Types and formatting for the pipeline overview shown in the sidebar.
 * Does not fetch or save the overview; the Sidebar does that.
 */

/** Overview values as passed to the Sidebar. Timestamps are strings as sent by the backend. */
export interface PipelineOverview {
  version: string;
  description: string;
  lastUpdate: string;
  createdAt: string; 
  stepCount: number;
  fileCount: number;
}

/** Overview values the Sidebar reports to its parent after a fetch or a save. */
export type PipelineOverviewUpdate = {
  version?: string;
  description?: string;
  activeVersionUid?: string;
  updatedAt?: string | null;
  createdAt?: string | null;
};

/** Response body of the backend overview endpoint (snake_case field names). */
export type PipelineOverviewResponse = {
  version?: string;
  description?: string;
  active_version_uid?: string;
  created_at?: string;
  updated_at?: string;
};

/**
 * A timestamp in the browser's locale format. An empty value gives "Never";
 * a value that does not parse as a date is returned unchanged.
 */
export const formatOverviewTimestamp = (value?: string) => {
  if (!value) return 'Never';
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? value : parsed.toLocaleString();
};
