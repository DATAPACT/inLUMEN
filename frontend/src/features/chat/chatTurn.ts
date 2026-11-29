/**
 * Helpers and response types for one chat turn in the editor.
 * Pure functions only: does not call the API and does not touch React state.
 */
import type { ChatMessage } from '@/features/chat/chatTypes';

/** New id for a chat turn: crypto.randomUUID() when available, otherwise a time and random based string. */
export const createChatTurnId = () => {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `turn-${Date.now()}-${Math.random().toString(36).slice(2)}`;
};

/** Short status text shown under an AI graph proposal; empty string when the message has no proposal status. */
export const graphProposalStatusLabel = (status: ChatMessage['graphProposalStatus']) => {
  if (status === 'pending') return 'Draft proposal · awaiting review';
  if (status === 'applied') return 'Proposal applied to canvas';
  if (status === 'discarded') return 'Proposal discarded · canvas unchanged';
  return '';
};

/** Number of nodes in an untyped graph value; 0 when it is not an object with a `nodes` array. */
export const graphNodeCount = (graph: unknown) =>
  graph && typeof graph === "object" && Array.isArray((graph as { nodes?: unknown }).nodes)
    ? (graph as { nodes: unknown[] }).nodes.length
    : 0;

/**
 * JSON body returned by the backend chat endpoints (send and stop).
 * All fields are optional because the backend may omit any of them.
 */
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
