import { IMPORT_ACCEPT } from '@/features/flow/designFromArtifact';
import React from 'react';
import { Panel } from 'reactflow';
import { AlertTriangle, CircleDot, Download, Redo2, Save, ShieldCheck, Trash2, Undo2, Upload } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';

type FlowCanvasActionsPanelProps = {
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  onSave: () => void;
  saveStatus?: React.ReactNode;
  onUndo: () => void;
  onRedo: () => void;
  onExportJson: () => void;
  onImportClick: () => void;
  onImport: (event: React.ChangeEvent<HTMLInputElement>) => void;
  showPortDetails: boolean;
  onTogglePortDetails: () => void;
  validationErrors: number;
  validationWarnings: number;
  onValidationClick: () => void;
  onClear: () => void;
  canUndo: boolean;
  canRedo: boolean;
  isHistoryRestoring?: boolean;
  previewGraphChanges?: boolean;
  onPreviewGraphChangesChange?: (enabled: boolean) => void;
};

export const FlowCanvasActionsPanel = ({
  fileInputRef,
  onSave,
  saveStatus,
  onUndo,
  onRedo,
  onExportJson,
  onImportClick,
  onImport,
  showPortDetails,
  onTogglePortDetails,
  validationErrors,
  validationWarnings,
  onValidationClick,
  onClear,
  canUndo,
  canRedo,
  isHistoryRestoring = false,
  previewGraphChanges = true,
  onPreviewGraphChangesChange,
}: FlowCanvasActionsPanelProps) => (
  <>
    <Panel position="top-center" className="mt-2 w-max max-w-[calc(100%-1.5rem)]">
      <div data-tour="canvas-actions" className="flex flex-wrap items-center gap-1 rounded-xl border border-border/80 bg-card/85 p-1.5 text-xs shadow-xl shadow-black/10 backdrop-blur-md [&_button:hover]:bg-muted [&_button:hover]:text-foreground">
      <Button size="sm" variant="outline" onClick={onSave} className="flex h-7 items-center gap-1 px-2.5">
        <Save className="h-3.5 w-3.5" />
        Save
      </Button>
      <div
        className="mx-1 flex items-center gap-2 rounded-lg border border-border/80 bg-background/50 px-2 py-1"
        title="Review AI graph changes before applying them"
      >
        <Switch
          id="preview-graph-changes"
          checked={previewGraphChanges}
          onCheckedChange={onPreviewGraphChangesChange}
          disabled={isHistoryRestoring}
          aria-label="Preview AI graph changes before applying"
          className="scale-75"
        />
        <Label htmlFor="preview-graph-changes" className="cursor-pointer whitespace-nowrap text-[11px] font-medium">
          Review AI changes
        </Label>
      </div>
      {saveStatus}
      <Button
        size="sm"
        variant="ghost"
        onClick={onUndo}
        disabled={!canUndo || isHistoryRestoring}
        title="Undo graph change"
        aria-label="Undo graph change"
        className="h-7 w-7 p-0"
      >
        <Undo2 className="h-3.5 w-3.5" />
      </Button>
      <Button
        size="sm"
        variant="ghost"
        onClick={onRedo}
        disabled={!canRedo || isHistoryRestoring}
        title="Redo graph change"
        aria-label="Redo graph change"
        className="h-7 w-7 p-0"
      >
        <Redo2 className="h-3.5 w-3.5" />
      </Button>
      <div className="mx-0.5 h-5 w-px bg-border" />
      <Button size="sm" variant="ghost" onClick={onExportJson} className="flex h-7 items-center gap-1 px-2" title="Export project JSON">
        <Download className="h-3.5 w-3.5" />
        JSON
      </Button>
      <Button
        size="sm"
        variant="ghost"
        className="flex h-7 items-center gap-1 px-2"
        onClick={onImportClick}
        title="Import Project JSON, an inLUMEN bundle ZIP, an Argo Workflows file, or a ZIP of code"
      >
        <Upload className="h-3.5 w-3.5" />
        Import
      </Button>
      <input
        ref={fileInputRef}
        type="file"
        accept={IMPORT_ACCEPT}
        className="hidden"
        onChange={onImport}
      />
      <Button
        size="sm"
        variant={showPortDetails ? "secondary" : "outline"}
        className="flex h-7 items-center gap-1 px-2"
        onClick={onTogglePortDetails}
        title={showPortDetails
          ? "Hide port names and validation details; connection handles remain visible"
          : "Show port names, types, and validation details"}
        aria-pressed={showPortDetails}
      >
        <CircleDot className="h-3.5 w-3.5" />
        {showPortDetails ? "Details" : "Compact"}
      </Button>
      <Button
        size="sm"
        variant="ghost"
        onClick={onClear}
        title="Clear canvas"
        aria-label="Clear canvas"
        className="h-7 w-7 p-0 text-red-400 hover:bg-red-500/10 hover:text-red-300"
      >
        <Trash2 className="h-3.5 w-3.5" />
      </Button>
      </div>
    </Panel>

    <Panel position="bottom-center" className="mb-3 max-w-[calc(100vw-1rem)]">
      <Button
        size="sm"
        variant="outline"
        className={validationErrors > 0
          ? "flex h-8 items-center gap-2 border-red-500/60 bg-card/90 px-3 text-red-500 shadow-lg backdrop-blur-md hover:bg-red-500/10 hover:text-red-500"
          : validationWarnings > 0
            ? "flex h-8 items-center gap-2 border-amber-500/60 bg-card/90 px-3 text-amber-500 shadow-lg backdrop-blur-md hover:bg-amber-500/10 hover:text-amber-500"
            : "flex h-8 items-center gap-2 border-emerald-500/50 bg-card/90 px-3 text-emerald-500 shadow-lg backdrop-blur-md hover:bg-emerald-500/10 hover:text-emerald-500"}
        onClick={onValidationClick}
        title="Graph checks only. Validate Task packages and run the pipeline to verify execution."
        aria-label="Open pipeline validation"
      >
        {validationErrors > 0 || validationWarnings > 0
          ? <AlertTriangle className="h-3.5 w-3.5" />
          : <ShieldCheck className="h-3.5 w-3.5" />}
        <span className="font-medium">Graph validation</span>
        <span>
          {validationErrors > 0
            ? `${validationErrors} error${validationErrors === 1 ? "" : "s"}${validationWarnings > 0 ? ` · ${validationWarnings} warning${validationWarnings === 1 ? "" : "s"}` : ""}`
            : validationWarnings > 0
              ? `${validationWarnings} warning${validationWarnings === 1 ? "" : "s"}`
              : "No issues"}
        </span>
      </Button>
    </Panel>
  </>
);
