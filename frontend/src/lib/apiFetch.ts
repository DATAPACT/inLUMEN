import { graphWrite, resetPersistence } from '@/features/flow/persistenceState';
import { AUTH_ENABLED } from '@/config/auth';

/**
 * Module-level token store.
 * Updated by AuthContext when an SSO_TOKEN postMessage is received from toolbox-ui.
 */
let _token: string | null = null;
let _workspaceId: string | null = null;

export const setAuthToken = (token: string | null): void => {
  _token = token;
};

export const setActiveWorkspaceId = (workspaceId: string | null): void => {
  if (_workspaceId !== workspaceId) resetPersistence();
  _workspaceId = workspaceId;
};

/**
 * Request time limits, in milliseconds. A limit covers the time until the
 * server starts to answer; reading a long answer body is not limited.
 * `null` means no limit.
 */
export const REQUEST_TIMEOUT_MS = 30_000;
export const LONG_REQUEST_TIMEOUT_MS = 5 * 60_000;

/**
 * Calls that are long by design. The first match sets the limit. The design
 * agent and chat, code generation and other model calls have no limit: the
 * user can stop them, and the server applies its own limits. Uploads,
 * downloads and reports get the long limit. Everything else, including the
 * polling of runs, generation jobs and the conversation (short requests
 * repeated), uses REQUEST_TIMEOUT_MS.
 */
export const LONG_REQUEST_RULES: ReadonlyArray<{ pattern: RegExp; method?: string; timeoutMs: number | null }> = [
  { pattern: /^\/simple_chat$/, timeoutMs: null },
  { pattern: /^\/agentic_generate_/, timeoutMs: null },
  { pattern: /^\/api\/pipeline\/generate-scripts$/, timeoutMs: null },
  { pattern: /^\/api\/nodes\/[^/]+\/generate-script$/, timeoutMs: null },
  { pattern: /^\/api\/pipeline\/design-from-artifact$/, timeoutMs: null },
  { pattern: /^\/api\/nodes\/[^/]+\/files$/, method: 'POST', timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/pipeline\/task-packages\/(validate|import|download)$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/pipeline-runs\/[^/]+\/(outputs|preview)\//, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/files\/content$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/provenance\//, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/workspace\/clear-all$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
];

export const requestTimeoutFor = (path: string, method = 'GET'): number | null => {
  const rule = LONG_REQUEST_RULES.find((item) =>
    item.pattern.test(path) && (!item.method || item.method === method.toUpperCase()));
  return rule ? rule.timeoutMs : REQUEST_TIMEOUT_MS;
};

/** Raised when the server does not start to answer within the time limit. */
export class RequestTimeoutError extends Error {
  constructor(public readonly timeoutMs: number) {
    super(`The server did not answer within ${Math.round(timeoutMs / 1000)} seconds. Check your connection and try again.`);
    this.name = 'RequestTimeoutError';
  }
}

const fetchWithTimeout = (url: string | URL, init: RequestInit | undefined, timeoutMs: number | null): Promise<Response> => {
  if (timeoutMs === null) return fetch(url, init);
  const controller = new AbortController();
  const callerSignal = init?.signal ?? null;
  const forwardAbort = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) forwardAbort();
  else callerSignal?.addEventListener('abort', forwardAbort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  return fetch(url, { ...init, signal: controller.signal })
    .catch((error: unknown) => {
      // A stop asked for by the caller keeps its own error (an AbortError).
      if (timedOut && !callerSignal?.aborted) throw new RequestTimeoutError(timeoutMs);
      throw error;
    })
    .finally(() => {
      clearTimeout(timer);
      callerSignal?.removeEventListener('abort', forwardAbort);
    });
};

/**
 * Drop-in replacement for `fetch` that injects `Authorization: Bearer <token>`
 * when AUTH_ENABLED is true and a token is available, and applies a time
 * limit (see REQUEST_TIMEOUT_MS and LONG_REQUEST_RULES). `timeoutMs` in the
 * options overrides the limit for one call; `null` removes it.
 */
export const apiFetch = (
  url: string,
  init?: RequestInit,
  options: { expectedGraphRevision?: string | null; timeoutMs?: number | null } = {},
): Promise<Response> => {
  const headers = new Headers(init?.headers);
  if (AUTH_ENABLED && _token) headers.set('Authorization', `Bearer ${_token}`);
  if (_workspaceId) headers.set('X-InLumen-Workspace-Id', _workspaceId);
  const path = new URL(url, window.location.origin).pathname;
  const mutation = !['GET', 'HEAD', 'OPTIONS'].includes((init?.method || 'GET').toUpperCase());
  const graph = /^\/api\/(graph\/|pipeline\/(task-packages\/import|graph|history\/restore|versions|overview)(\/|$)|reusable-pipelines(\/|$)|nodes\/[^/]+\/files(\/text)?$)/.test(path);
  const method = (init?.method || 'GET').toUpperCase();
  const timeoutMs = options.timeoutMs !== undefined ? options.timeoutMs : requestTimeoutFor(path, method);
  const send = () => fetchWithTimeout(url, (AUTH_ENABLED && _token) || _workspaceId || headers.has("If-Match") ? { ...init, headers } : init, timeoutMs);
  if (mutation && graph) return graphWrite((revision) => {
    const expectedRevision = options.expectedGraphRevision === undefined
      ? revision
      : options.expectedGraphRevision;
    if (expectedRevision) headers.set('If-Match', expectedRevision);
    else headers.delete('If-Match');
    return send();
  }, {
    ...(options.expectedGraphRevision !== undefined
      ? { expectedRevision: options.expectedGraphRevision }
      : {}),
    ...(options.expectedGraphRevision === undefined ? {
      readGraph: () => {
        const readHeaders = new Headers(headers);
        readHeaders.delete('If-Match');
        return fetchWithTimeout(new URL('/api/pipeline/graph', new URL(url, window.location.origin)), { headers: readHeaders }, REQUEST_TIMEOUT_MS);
      },
    } : {}),
    preservesGraph: path === '/api/reusable-pipelines',
    // Rejected files and reusable pipelines belong to their forms; no graph write occurred.
    validationStatuses: path.endsWith('/task-packages/import') ? [400, 404, 413, 415, 422] : /^\/api\/(nodes\/[^/]+\/files(\/text)?|reusable-pipelines(\/.*)?)$/.test(path) ? [400, 404, 413, 415, 422] : undefined,
  });
  return send();
};
