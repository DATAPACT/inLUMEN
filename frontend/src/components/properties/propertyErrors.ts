import { toast } from "sonner";

// A save that ends because the user switched workspace is expected; the new
// workspace loads its own graph, so there is nothing to tell the user.
const WORKSPACE_CHANGED_MESSAGE = "The workspace changed.";

// Error texts such as "Failed to fetch" have no full stop; add one before more text follows.
export const asSentence = (text: string) => (/[.!?]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`);

export const reportNodePropertySaveError = (error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  if (message === WORKSPACE_CHANGED_MESSAGE) return;
  // One toast id: repeated failures while typing replace the message instead of stacking.
  toast.error("Could not save the step properties", {
    id: "node-property-save",
    description: `${asSentence(message)} Your edits are still shown, so you can save again.`,
  });
};

export const reportSecretRemovalError = (error: unknown) => {
  // One toast id: removing several secrets while offline gives one message, not one per secret.
  toast.error("Could not remove a stored secret", {
    id: "node-secret-removal",
    description: `${asSentence(error instanceof Error ? error.message : String(error))} The value may still be stored for this step.`,
  });
};
