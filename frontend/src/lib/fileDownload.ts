/**
 * Small helpers for building download file names and saving a Blob in the browser.
 * Does not call the API; callers fetch the data and pass the Blob in.
 */

/** Current UTC time as an ISO string with ':' and '.' replaced by '-', safe for file names. */
export const createDownloadTimestamp = () =>
  new Date().toISOString().replace(/[:.]/g, "-");

/** Lower-case slug of a label (non-alphanumeric runs become '-'); returns "main" when nothing is left. */
export const safeDownloadLabel = (value: string) =>
  value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "") || "main";

/**
 * Saves a Blob as a file by clicking a temporary <a download> link.
 * Side effects: adds and removes a DOM node, creates and revokes an object URL.
 */
export const downloadBlob = (blob: Blob, filename: string) => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
};
