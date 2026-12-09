/**
 * React Flow node renderer for pipeline components: header, description, port handles and,
 * in advanced mode, port lists and validation counts.
 * Display only: it reads validation results and display mode from PortDisplayContext and
 * does not validate, call the API or change node data.
 */
import React, { useContext } from 'react';
import { Handle, Position } from 'reactflow';
import { cn } from '@/lib/utils';
import {
  Boxes,
  FileInput,
  FileOutput,
  GitBranch,
  PanelLeft,
  Zap,
} from 'lucide-react';
import {
  getStepTypeLabel,
  normalizeNodePorts,
  normalizeType,
  type NodePorts,
} from '@/features/nodes/nodeSchema';
import { PortDisplayContext } from '@/features/nodes/PortDisplayContext';
import { describePortType, effectivePortType, inferOutputTypes } from '@/features/flow/portTypes';

interface NodeProps {
  id: string;
  data: {
    label: string;
    description?: string;
    type: string;
    content?: string;
    active?: boolean;
    ports?: Partial<NodePorts>;
    template_label?: string;
    implementation?: Record<string, unknown>;
    param?: Record<string, unknown>;
    subpipeline?: {
      reference?: {
        pipeline_name?: string;
        version_name?: string;
      };
    };
  };
  selected: boolean;
}

const icons = {
  source: FileInput,
  task: Zap,
  destination: FileOutput,
  flow: GitBranch,
  subpipeline: Boxes,
};

const portPosition = (index: number, count: number) =>
  `${((index + 1) / (count + 1)) * 100}%`;

const PortList = ({
  title,
  ports,
  align,
}: {
  title: string;
  ports: NodePorts['inputs'];
  align: 'left' | 'right';
}) => (
  <div className={cn('min-w-0', align === 'right' && 'text-right')}>
    <div className="mb-0.5 text-[11px] font-medium text-node-subtle">
      {title}
    </div>
    <div className="space-y-0.5">
      {ports.map((port) => (
        <div
          key={port.id}
          className={cn(
            'flex min-w-0 items-baseline gap-1 text-[11px] leading-4',
            align === 'right' && 'justify-end',
          )}
        >
          <span className="truncate font-mono text-node-foreground">{port.name}</span>
          {port.type !== 'any' && (
            <span className="shrink-0 text-node-subtle" title={describePortType(port.type)}>{port.type}</span>
          )}
          {port.required && <span className="shrink-0 text-[hsl(var(--type-task-text))]" title="Required">*</span>}
        </div>
      ))}
    </div>
  </div>
);

/**
 * Card for one pipeline node, with one handle per input and output port. Untyped output ports
 * show the type inferred from the node's files or artifact contract.
 */
export const CustomNode: React.FC<NodeProps> = ({ id, data, selected }) => {
  const display = useContext(PortDisplayContext);
  const validationIssues = display.validationByNode[id] || [];
  const validationErrors = validationIssues.filter((issue) => issue.severity === 'error').length;
  const validationWarnings = validationIssues.filter((issue) => issue.severity === 'warning').length;
  const visualType = normalizeType(data.type);
  // Compact mode collapses labels and validation details, but handles always
  // remain visible so connections are understandable and editable.
  const showPortDetails = display.advanced || visualType === 'flow';
  const declaredPorts = normalizeNodePorts(data.ports, visualType);
  // Untyped outputs show what their contract (files or declared artifacts) carries.
  const inferredOutputs = inferOutputTypes(
    visualType,
    data as unknown as Record<string, unknown>,
    declaredPorts.outputs.map((port) => port.id),
  );
  const ports = {
    ...declaredPorts,
    outputs: declaredPorts.outputs.map((port) => ({
      ...port,
      type: effectivePortType(port.type, inferredOutputs[port.id]),
    })),
  };
  const Icon = icons[visualType] || PanelLeft;
  const templateLabel = String(data.template_label || '').trim();
  const structuralDefaults = new Set([
    'Source',
    'Custom',
    'Task',
    'Blank Task',
    'Sink',
    'Destination',
    'Flow',
    'Subpipeline',
  ]);
  const showTemplate = visualType !== 'source' && templateLabel && !structuralDefaults.has(templateLabel);

  return (
    <div
      data-step-type={visualType}
      data-selected={selected ? 'true' : undefined}
      data-validation={validationErrors > 0 ? 'error' : validationWarnings > 0 ? 'warning' : undefined}
      className={cn(
        'pipeline-node relative overflow-visible rounded-xl border',
        showPortDetails ? 'w-[232px] px-3 py-2.5' : 'w-[196px] px-3 py-2.5',
        data.active && 'animate-pulse',
      )}
    >
      <div className="pipeline-node-bar absolute inset-y-3 left-0 w-0.5 rounded-r-full" />

      {ports.inputs.map((port, index) => (
        <Handle
          key={`input-${port.id}`}
          id={port.id}
          type="target"
          position={Position.Left}
          title={`${port.name}${port.type !== 'any' ? ` · ${port.type}` : ''}${port.description ? ` — ${port.description}` : ''}`}
          style={{ top: portPosition(index, ports.inputs.length) }}
          className="node-port-handle node-port-handle-input"
        />
      ))}

      <div className="flex items-start gap-2.5">
        <div className="pipeline-node-icon mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg">
          <Icon className="h-4 w-4" />
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5 text-[11px] leading-4 text-node-muted">
            <span className="pipeline-node-type shrink-0 font-medium">
              {getStepTypeLabel(visualType)}
            </span>
            {showTemplate && (
              <>
                <span className="text-node-subtle">/</span>
                <span className="truncate">{templateLabel}</span>
              </>
            )}
          </div>

          <div className="mt-0.5 flex items-baseline justify-between gap-2">
            <div className="truncate text-sm font-semibold leading-5 text-node-foreground">{data.label}</div>
          </div>

          {data.description && (
            <div className={cn(
              'mt-1 text-xs leading-4 text-node-muted',
              showPortDetails ? 'line-clamp-2' : 'line-clamp-1',
            )}>
              {data.description}
            </div>
          )}

          {visualType === 'flow' && (
            <div className="pipeline-node-note mt-1.5 rounded-md px-1.5 py-1 text-[11px] leading-4">
              {templateLabel === 'Condition'
                ? `If ${String(data.param?.expression || '…set an expression')}`
                : templateLabel === 'Parallel Map'
                  ? `Steps up to Collect run once per item · max ${String(data.param?.max_concurrency || 4)} at once`
                  : templateLabel === 'Collect'
                    ? 'Gathers every per-item result into one collection'
                    : 'Choose Condition, Parallel Map, or Collect'}
            </div>
          )}

          {showPortDetails && validationIssues.length > 0 && (
            <div className={cn(
              'mt-1 text-[11px] font-medium',
              validationErrors > 0 ? 'text-[hsl(var(--danger-text))]' : 'text-[hsl(var(--type-task-text))]',
            )}>
              {validationErrors > 0 ? `${validationErrors} validation error${validationErrors === 1 ? '' : 's'}` : `${validationIssues.length} validation warning${validationIssues.length === 1 ? '' : 's'}`}
            </div>
          )}
        </div>
      </div>

      {showPortDetails && (ports.inputs.length > 0 || ports.outputs.length > 0) && (
        <div className="mt-2 grid grid-cols-2 gap-3 border-t border-node-divider pt-1.5">
          {ports.inputs.length > 0 ? (
            <PortList title="In" ports={ports.inputs} align="left" />
          ) : <div />}
          {ports.outputs.length > 0 && (
            <PortList title="Out" ports={ports.outputs} align="right" />
          )}
        </div>
      )}

      {visualType === 'subpipeline' && data.subpipeline?.reference && (
        <div className="pipeline-node-note mt-2 rounded-md px-2 py-1.5 text-[11px] leading-4">
          References {data.subpipeline.reference.pipeline_name || 'reusable pipeline'}
        </div>
      )}

      {ports.outputs.map((port, index) => (
        <Handle
          key={`output-${port.id}`}
          id={port.id}
          type="source"
          position={Position.Right}
          title={`${port.name}${port.type !== 'any' ? ` · ${port.type}` : ''}${port.description ? ` — ${port.description}` : ''}`}
          style={{ top: portPosition(index, ports.outputs.length) }}
          className="node-port-handle node-port-handle-output"
        />
      ))}
    </div>
  );
};

/** Node type map for React Flow; every pipeline node uses type "custom". */
export const nodeTypes = {
  custom: CustomNode,
};
