export interface PipelineOverview {
  version: string;
  description: string;
  lastUpdate: string;
  createdAt: string; 
  stepCount: number;
  fileCount: number;
}

export type PipelineOverviewUpdate = {
  version?: string;
  description?: string;
  activeVersionUid?: string;
  updatedAt?: string | null;
  createdAt?: string | null;
};

export type PipelineOverviewResponse = {
  version?: string;
  description?: string;
  active_version_uid?: string;
  created_at?: string;
  updated_at?: string;
};

export const formatOverviewTimestamp = (value?: string) => {
  if (!value) return 'Never';
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? value : parsed.toLocaleString();
};
