/**
 * The short request reference that error messages end with, for example
 * "Could not save. (Reference: 01234567)". apiFetch adds it to failed answers
 * with status 500 or higher; helpers that add text to a message use these
 * functions so that the reference stays last and the punctuation stays clean.
 */

/** Characters of the request id that an error message shows. */
export const ERROR_REFERENCE_LENGTH = 8;

const REFERENCE_AT_END = /\s*\(Reference: ([A-Za-z0-9-]+)\)\s*$/;

/** The text with a full stop at the end unless it already ends with . ! or ?. */
const sentence = (text: string) => {
  const trimmed = text.trim();
  return !trimmed || /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
};

/** Split "Message. (Reference: 01234567)" into the message and the reference id (null when absent). */
export const splitErrorReference = (text: string): { message: string; reference: string | null } => {
  const match = REFERENCE_AT_END.exec(text);
  return match
    ? { message: text.slice(0, match.index).trim(), reference: match[1] }
    : { message: text.trim(), reference: null };
};

/**
 * Make the message a sentence and put "(Reference: <id>)" after it. `requestId`
 * is shortened to ERROR_REFERENCE_LENGTH characters; null or empty adds nothing.
 */
export const appendErrorReference = (message: string, requestId: string | null | undefined) => {
  if (!requestId) return sentence(message);
  return `${sentence(message)} (Reference: ${requestId.slice(0, ERROR_REFERENCE_LENGTH)})`.trim();
};

/**
 * The message as a sentence, keeping a trailing reference last:
 * "Failed to fetch" gives "Failed to fetch.", "Failed (Reference: ab12cd34)" gives
 * "Failed. (Reference: ab12cd34)".
 */
export const errorSentence = (text: string) => {
  const { message, reference } = splitErrorReference(text);
  return appendErrorReference(message, reference);
};
