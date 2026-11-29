import type { ChatMessage } from '@/features/chat/chatTypes';

export const createChatTurnId = () => {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `turn-${Date.now()}-${Math.random().toString(36).slice(2)}`;
};

export const graphProposalStatusLabel = (status: ChatMessage['graphProposalStatus']) => {
  if (status === 'pending') return 'Draft proposal · awaiting review';
  if (status === 'applied') return 'Proposal applied to canvas';
  if (status === 'discarded') return 'Proposal discarded · canvas unchanged';
  return '';
};

export const graphNodeCount = (graph: unknown) =>
  graph && typeof graph === "object" && Array.isArray((graph as { nodes?: unknown }).nodes)
    ? (graph as { nodes: unknown[] }).nodes.length
    : 0;

export type ChatApiResponse = {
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
