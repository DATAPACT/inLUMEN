/**
 * Chat side panel: message list, canvas sync warning, prompt suggestions and the input box.
 * Presentational only: it does not call the API or hold the conversation; all data
 * comes from props and all actions are callbacks to the parent.
 */
import React from 'react';
import {
  AlertTriangle,
  Download,
  Save,
  Send,
  Square,
  CornerDownRight,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Textarea } from '@/components/ui/textarea';
import { ChatbotConfig, formatProviderLabel } from '@/features/chat/chatbotService';
import { CanvasSyncStatus, ChatMessage } from '@/features/chat/chatTypes';
import { sanitizeAssistantMessage } from '@/features/chat/messageSafety';
import { cn } from '@/lib/utils';
import { AssistantMessageContent } from './AssistantMessageContent';

type ChatPanelProps = {
  canSend?: boolean;
  historyError?: string;
  hasOlder?: boolean;
  loadingOlder?: boolean;
  onLoadOlder?: () => void;
  activeConfig: ChatbotConfig;
  conversation: ChatMessage[];
  conversationEndRef: React.RefObject<HTMLDivElement | null>;
  canvasSyncStatus: CanvasSyncStatus;
  isProcessing: boolean;
  userInput: string;
  promptSuggestions: string[];
  onUserInputChange: (value: string) => void;
  onSendMessage: () => void;
  onStopProcessing: () => void;
  onClearConversation: () => void;
  onSaveConversation: () => void;
  onExportConversation: () => void;
  onSuggestionClick: (prompt: string) => void;
};

/**
 * Renders the chat panel. Assistant text is passed through sanitizeAssistantMessage
 * before display. Enter calls `onSendMessage` (Shift+Enter adds a new line) without
 * checking `canSend`; the button is the only control disabled by it.
 */
export const ChatPanel = ({
  canSend = true,
  historyError = '',
  hasOlder = false,
  loadingOlder = false,
  onLoadOlder,
  activeConfig,
  conversation,
  conversationEndRef,
  canvasSyncStatus,
  isProcessing,
  userInput,
  promptSuggestions,
  onUserInputChange,
  onSendMessage,
  onStopProcessing,
  onClearConversation,
  onSaveConversation,
  onExportConversation,
  onSuggestionClick,
}: ChatPanelProps) => {
  const conversationStatus = isProcessing
    ? "Thinking through your graph..."
    : conversation.length > 0
      ? `${conversation.length} message${conversation.length === 1 ? "" : "s"} in session`
      : "Ready to design";
  const hasConversation = conversation.length > 0 || isProcessing;
  const showSyncStatus =
    canvasSyncStatus.state === 'warning' || canvasSyncStatus.state === 'error';
  const syncStatusClass =
    canvasSyncStatus.state === 'error'
      ? 'border-rose-500/25 bg-rose-500/10 text-rose-600'
      : 'border-amber-500/25 bg-amber-500/10 text-amber-600';

  return (
    <div data-tour="chat" className="flex h-full flex-col overflow-hidden border-l border-border bg-card/95 text-card-foreground">
      <div className="border-b border-border px-3 py-3">
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-primary-text" />
              <p className="text-xs font-medium text-primary-text">
                Pipeline chat
              </p>
            </div>
            <p className="mt-1 text-sm font-medium text-foreground">
              {conversationStatus}
            </p>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              Using {formatProviderLabel(activeConfig.provider)} / {activeConfig.model}
            </p>
            {showSyncStatus && (
              <div
                role="alert"
                className={cn(
                  "mt-2 flex items-start gap-2 rounded-md border px-2 py-1.5 text-[11px] leading-4",
                  syncStatusClass,
                )}
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span className="min-w-0 flex-1 wrap-break-word">
                  {canvasSyncStatus.message}
                </span>
              </div>
            )}
          </div>

        </div>

        {/* Save, Export and Clear only appear once there is something to act on. */}
        {hasConversation && <div className="mt-3 flex flex-wrap items-center gap-2">
          <div className="mr-auto" />
          <Button
            variant="outline"
            size="sm"
            onClick={onSaveConversation}
            disabled={conversation.length === 0}
            className="h-8 rounded-xl px-3 text-xs"
          >
            <Save className="h-3.5 w-3.5" />
            Save
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={onExportConversation}
            disabled={conversation.length === 0}
            className="h-8 rounded-xl px-3 text-xs"
          >
            <Download className="h-3.5 w-3.5" />
            Export
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={onClearConversation}
            disabled={isProcessing}
            className="h-8 rounded-xl px-3 text-xs text-muted-foreground"
          >
            Clear
          </Button>
        </div>}
      </div>

      {historyError && <p role="alert" className="px-3 py-2 text-xs text-amber-600">{historyError}</p>}
      <div className="flex min-h-0 flex-1 flex-col">
        <ScrollArea className="min-h-0 flex-1">
          {hasConversation ? (
            <div className="space-y-4 px-3 py-3">
              {hasOlder && <Button variant="outline" size="sm" onClick={onLoadOlder} disabled={loadingOlder}>
                {loadingOlder ? 'Loading…' : 'Load older messages'}
              </Button>}
              {conversation.map((msg, index) => (
                <div
                  key={msg.id || index}
                  className={cn("flex", msg.role === 'user' ? "justify-end" : "justify-start")}
                >
                  <div className="max-w-[92%] space-y-1.5">
                    <div
                      className={cn(
                        "flex items-center gap-2 text-[11px] font-medium",
                        msg.role === 'user' ? "justify-end text-primary-text" : "text-muted-foreground",
                      )}
                    >
                      <span
                        className={cn(
                          "h-2 w-2 rounded-full",
                          msg.role === 'user' ? "bg-primary-text" : "bg-[hsl(var(--type-source))]",
                        )}
                      />
                      {msg.role === 'user' ? "You" : "Pipeline Copilot"}
                    </div>
                    <div
                      className={cn(
                        "rounded-[18px] border px-3 py-2.5 text-sm leading-6 shadow-xs",
                        msg.role === 'user'
                          ? "border-transparent bg-primary text-primary-foreground"
                        : "border-border bg-muted/55 text-foreground",
                      )}
                    >
                      {msg.graphProposalStatus && (
                        <div
                          className={cn(
                            "mb-2 rounded-lg border px-2 py-1 text-[11px] font-medium",
                            msg.graphProposalStatus === 'pending' && "border-amber-400/30 bg-amber-400/10 text-amber-600",
                            msg.graphProposalStatus === 'applied' && "border-emerald-400/30 bg-emerald-400/10 text-emerald-600",
                            msg.graphProposalStatus === 'discarded' && "border-rose-400/30 bg-rose-400/10 text-rose-600",
                          )}
                        >
                          {msg.graphProposalStatus === 'pending' && 'Draft proposal · awaiting review'}
                          {msg.graphProposalStatus === 'applied' && 'Proposal applied to canvas'}
                          {msg.graphProposalStatus === 'discarded' && 'Proposal discarded · canvas unchanged'}
                        </div>
                      )}
                      {(msg.status === 'failed' || msg.status === 'cancelled') && <p className="mb-1 text-xs text-muted-foreground">
                        {msg.status === 'failed' ? 'Request failed' : 'Stopped'}
                      </p>}
                      {msg.role === 'assistant' ? (
                        <AssistantMessageContent
                          content={sanitizeAssistantMessage(msg.content)}
                        />
                      ) : (
                        <div className="whitespace-pre-wrap wrap-break-word">
                          {msg.content}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              ))}

              {isProcessing && (
                <div className="flex justify-start">
                  <div className="max-w-[90%] space-y-1.5">
                    <div className="flex items-center gap-2 text-[11px] font-medium text-muted-foreground">
                      <span className="h-2 w-2 rounded-full bg-[hsl(var(--type-source))]" />
                      Pipeline Copilot
                    </div>
                    <div className="rounded-[18px] border border-border bg-muted/55 px-3 py-2.5 text-sm text-muted-foreground shadow-xs">
                      <div className="flex items-center gap-3">
                        <span className="h-4 w-4 animate-spin rounded-full border-2 border-muted-foreground/30 border-t-primary-text" />
                        Working through the next pipeline revision...
                      </div>
                    </div>
                  </div>
                </div>
              )}

              <div ref={conversationEndRef} />
            </div>
          ) : (
            <div className="flex h-full flex-col justify-center px-3 py-4">
              <p className="text-sm font-medium text-foreground">
                Describe the pipeline you want to build.
              </p>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">
                Use the chat to add steps, refine the graph, or ask for deployment artifacts.
              </p>

              <p className="mt-5 text-[11px] font-medium text-muted-foreground">Try one of these</p>
              <div className="mt-1.5 space-y-1.5">
                {promptSuggestions.slice(0, 3).map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={() => onSuggestionClick(prompt)}
                    title={prompt}
                    className="group flex w-full items-start gap-2 rounded-lg border border-border px-2.5 py-2 text-left text-xs leading-5 text-foreground transition-colors hover:border-primary-text/40 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <CornerDownRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground group-hover:text-primary-text" />
                    <span className="line-clamp-2">{prompt}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </ScrollArea>

        <div className="border-t border-border p-3">
          <div className="rounded-[20px] border border-border bg-background/85 p-2.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]">
            <Textarea
              className="min-h-[72px] resize-none border-0 bg-transparent px-1 text-sm leading-6 text-foreground shadow-none placeholder:text-muted-foreground focus-visible:ring-0"
              placeholder="Describe the pipeline..."
              value={userInput}
              onChange={(e) => onUserInputChange(e.target.value)}
              rows={3}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  onSendMessage();
                }
              }}
            />

            <div className="mt-2 flex items-center justify-between gap-2 border-t border-border pt-2">
              <p className="min-w-0 truncate text-[11px] text-muted-foreground" title="Enter sends. Shift+Enter adds a new line.">
                Shift+Enter for a new line
              </p>
              <Button
                onClick={isProcessing ? onStopProcessing : onSendMessage}
                disabled={!isProcessing && (!canSend || !userInput.trim())}
                className={cn(
                  "h-9 shrink-0 rounded-xl px-3.5 font-semibold",
                  isProcessing && "bg-destructive text-destructive-foreground hover:bg-destructive/90",
                )}
              >
                {isProcessing ? (
                  <>
                    <Square className="h-4 w-4 fill-current" />
                    Stop
                  </>
                ) : (
                  <>
                    <Send className="h-4 w-4" />
                    Send
                  </>
                )}
              </Button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
