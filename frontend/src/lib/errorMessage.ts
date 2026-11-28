/**
 * Turns a caught value into text for the user interface.
 * Pure helper: it does not log, show toasts or rethrow.
 */

/** The message of an Error instance; any other thrown value gives `fallback`. */
export const errorToMessage = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;
