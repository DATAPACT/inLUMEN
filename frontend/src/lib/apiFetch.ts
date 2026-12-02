import { graphWrite, resetPersistence } from '@/features/flow/persistenceState';
import { practiceAnswer } from '@/features/flow/practiceCanvas';
import { AUTH_ENABLED } from '@/config/auth';
import { appendErrorReference, splitErrorReference } from '@/lib/errorReference';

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
 *
 * Only reads (GET and HEAD) get a limit by default. Other methods get none,
 * unless the caller passes `timeoutMs`: stopping a write in the browser does
 * not stop it on the server, and a retry after a timeout could start a second
 * code generation job or a second run, or save over a revision that the first
 * write already changed.
 */
export const REQUEST_TIMEOUT_MS = 30_000;
export const LONG_REQUEST_TIMEOUT_MS = 5 * 60_000;

const LIMITED_METHODS = new Set(['GET', 'HEAD']);

/**
 * Reads that are slow by design: downloads of files, bundles and reports,
 * and previews of run outputs that may be large. The first match sets the
 * limit. Every other read, including the polling of runs, generation jobs
 * and the conversation (short requests repeated), uses REQUEST_TIMEOUT_MS.
 */
export const LONG_READ_RULES: ReadonlyArray<{ pattern: RegExp; timeoutMs: number | null }> = [
  { pattern: /^\/api\/pipeline\/task-packages\/download$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/task-package-template$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/pipeline-runs\/[^/]+\/(outputs|preview)\//, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/pipeline-runs\/[^/]+\/bundle$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/files\/content$/, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
  { pattern: /^\/api\/provenance\//, timeoutMs: LONG_REQUEST_TIMEOUT_MS },
];

export const requestTimeoutFor = (path: string, method = 'GET'): number | null => {
  if (!LIMITED_METHODS.has(method.toUpperCase())) return null;
  const rule = LONG_READ_RULES.find((item) => item.pattern.test(path));
  return rule ? rule.timeoutMs : REQUEST_TIMEOUT_MS;
};

/** Raised when the server does not start to answer within the time limit. */
export class RequestTimeoutError extends Error {
  constructor(public readonly timeoutMs: number) {
    super(`The server did not answer within ${Math.round(timeoutMs / 1000)} seconds. Check your connection and try again.`);
    this.name = 'RequestTimeoutError';
  }
}

/**
 * One signal that aborts when either input aborts. The caller's signal must
 * keep working while the body is read, after the headers have arrived.
 * AbortSignal.any holds its inputs weakly, so nothing stays attached to a
 * long-lived caller signal; the fallback uses one-time listeners.
 */
export const combineSignals = (caller: AbortSignal, own: AbortSignal): AbortSignal => {
  if (typeof AbortSignal.any === 'function') return AbortSignal.any([caller, own]);
  const combined = new AbortController();
  if (caller.aborted) combined.abort(caller.reason);
  else caller.addEventListener('abort', () => combined.abort(caller.reason), { once: true });
  own.addEventListener('abort', () => combined.abort(own.reason), { once: true });
  return combined.signal;
};

const fetchWithTimeout = (url: string | URL, init: RequestInit | undefined, timeoutMs: number | null): Promise<Response> => {
  if (timeoutMs === null) return fetch(url, init);
  const timeout = new AbortController();
  const callerSignal = init?.signal ?? null;
  const signal = callerSignal ? combineSignals(callerSignal, timeout.signal) : timeout.signal;
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    timeout.abort();
  }, timeoutMs);
  return fetch(url, { ...init, signal })
    .catch((error: unknown) => {
      // A stop asked for by the caller keeps its own error (an AbortError).
      if (timedOut && !callerSignal?.aborted) throw new RequestTimeoutError(timeoutMs);
      throw error;
    })
    .finally(() => clearTimeout(timer));
};

/**
 * Add a short reference to the request id to a failed JSON answer of the server.
 *
 * The backend answers an error with `{"error", "code", "request_id"}` and
 * the header `X-Request-ID` (see `backend/flask_setup.py`). It logs the full
 * request id with the error. The callers build the message they show from the
 * `error` field, so this function rewrites that field once, here, for every
 * caller, as "<error as a sentence> (Reference: <first 8 characters>)". A user
 * can copy the reference, and an administrator finds the log entry by
 * searching for it as a prefix.
 *
 * Only server errors (status 500 or higher) get the reference; a validation
 * answer (400, 404, 409, 422 ...) keeps its message as it is. A network failure
 * has no answer and so no request id. Answers that are not JSON, have no string
 * `error` or carry no request id are returned unchanged.
 */
export const withErrorReference = async (response: Response): Promise<Response> => {
  if (response.status < 500) return response;
  if (!(response.headers.get('Content-Type') || '').toLowerCase().includes('application/json')) return response;
  let payload: unknown;
  try {
    payload = await response.clone().json();
  } catch {
    return response;
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return response;
  const body = payload as Record<string, unknown>;
  const requestId = typeof body.request_id === 'string' && body.request_id
    ? body.request_id
    : response.headers.get('X-Request-ID');
  if (!requestId || typeof body.error !== 'string') return response;
  if (splitErrorReference(body.error).reference) return response;
  const headers = new Headers(response.headers);
  // The new body has another length; the old values would be wrong.
  headers.delete('Content-Length');
  headers.delete('Content-Encoding');
  return new Response(JSON.stringify({ ...body, error: appendErrorReference(body.error, requestId) }), {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
};

/**
 * Drop-in replacement for `fetch` that injects `Authorization: Bearer <token>`
 * when AUTH_ENABLED is true and a token is available, and applies a time
 * limit to reads (see REQUEST_TIMEOUT_MS and LONG_READ_RULES). `timeoutMs` in the
 * options overrides the limit for one call; `null` removes it. A server error
 * answer gets a reference to its request id (see withErrorReference).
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
  const send = () => fetchWithTimeout(url, (AUTH_ENABLED && _token) || _workspaceId || headers.has("If-Match") ? { ...init, headers } : init, timeoutMs)
    .then(withErrorReference);
  if (mutation && graph) {
    // The tour's practice canvas is never saved (see practiceCanvas.ts).
    const practice = practiceAnswer(path);
    if (practice) return practice;
  }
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
        // Part of a graph write: no limit, as for the write itself.
        return fetch(new URL('/api/pipeline/graph', new URL(url, window.location.origin)), { headers: readHeaders });
      },
    } : {}),
    preservesGraph: path === '/api/reusable-pipelines',
    // Rejected files and reusable pipelines belong to their forms; no graph write occurred.
    validationStatuses: path.endsWith('/task-packages/import') ? [400, 404, 413, 415, 422] : /^\/api\/(nodes\/[^/]+\/files(\/text)?|reusable-pipelines(\/.*)?)$/.test(path) ? [400, 404, 413, 415, 422] : undefined,
  });
  return send();
};
