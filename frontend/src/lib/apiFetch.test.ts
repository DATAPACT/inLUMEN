import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";


describe("apiFetch", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    globalThis.fetch = originalFetch;
  });

  it("leaves requests untouched when authentication is disabled", async () => {
    vi.stubEnv("VITE_AUTH_ENABLED", "false");
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    globalThis.fetch = fetchMock;
    const { apiFetch, setAuthToken } = await import("@/lib/apiFetch");
    const init = { method: "GET", headers: { Accept: "application/json" } };

    setAuthToken("token-that-must-not-be-sent");
    await apiFetch("https://example.test/health", init);

    // Only the time limit signal is added; headers are passed through as given.
    expect(fetchMock).toHaveBeenCalledWith("https://example.test/health", { ...init, signal: expect.any(AbortSignal) });
    expect(fetchMock.mock.calls[0][1].headers).toBe(init.headers);
  });

  it("injects the bearer token without discarding existing headers", async () => {
    vi.stubEnv("VITE_AUTH_ENABLED", "true");
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    globalThis.fetch = fetchMock;
    const { apiFetch, setAuthToken } = await import("@/lib/apiFetch");

    setAuthToken("sso-token");
    await apiFetch("https://example.test/pipelines", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });

    const [, requestInit] = fetchMock.mock.calls[0];
    const headers = new Headers(requestInit.headers);
    expect(requestInit.method).toBe("POST");
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("Authorization")).toBe("Bearer sso-token");
  });

  it("injects the active workspace selector", async () => {
    vi.stubEnv("VITE_AUTH_ENABLED", "true");
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    globalThis.fetch = fetchMock;
    const { apiFetch, setActiveWorkspaceId } = await import("@/lib/apiFetch");

    setActiveWorkspaceId("workspace-123");
    await apiFetch("https://example.test/pipelines");

    const [, requestInit] = fetchMock.mock.calls[0];
    const headers = new Headers(requestInit.headers);
    expect(headers.get("X-InLumen-Workspace-Id")).toBe("workspace-123");
  });
});

it('serializes Overview and reusable-catalog updates with canvas saves', async () => {
  vi.resetModules();
  const { apiFetch } = await import('@/lib/apiFetch');
  const { captureGraphRevision, resetPersistence } = await import('@/features/flow/persistenceState');
  resetPersistence();
  captureGraphRevision(new Response('{}', { headers: { ETag: '"1"' } }));
  const seen: (string | null)[] = [];
  const mock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
    seen.push(new Headers(init?.headers).get('If-Match'));
    return new Response('{}', { headers: { ETag: `"${seen.length + 1}"` } });
  });
  try {
    await Promise.all([
      apiFetch('/api/pipeline/overview', { method: 'POST', body: '{}' }),
      apiFetch('/api/reusable-pipelines', { method: 'POST', body: '{}' }),
      apiFetch('/api/graph/nodes/position', { method: 'POST', body: '{}' }),
    ]);
    expect(seen).toEqual(['"1"', '"2"', '"3"']);
  } finally { mock.mockRestore(); }
});

it('serializes file upload, removal and text edits with the next canvas save', async () => {
  vi.resetModules();
  const { uploadNodeFile, removeNodeFile, updateNodeTextFile, updateNodePropertiesInBackend } = await import('@/features/nodes/nodePersistence');
  const { captureGraphRevision, resetPersistence, getPersistenceState } = await import('@/features/flow/persistenceState');
  resetPersistence();
  captureGraphRevision(new Response('{}', { headers: { ETag: '"10"' } }));
  const seen: (string | null)[] = [];
  const mock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
    seen.push(new Headers(init?.headers).get('If-Match'));
    return new Response('{}', { headers: { ETag: `"${10 + seen.length}"` } });
  });
  try {
    await Promise.all([
      uploadNodeFile('source/1', new File(['input'], 'input.txt'), 'data'),
      removeNodeFile('source/1', 'old.txt'),
      updateNodeTextFile('source/1', 'input.txt', 'edited'),
      updateNodePropertiesInBackend('source/1', { label: 'Source' }),
    ]);
    expect(seen).toEqual(['"10"', '"11"', '"12"', '"13"']);
    expect(getPersistenceState()).toEqual({ pending: 0, error: null, conflict: false });
  } finally { mock.mockRestore(); }
});

it('does not freeze canvas saves when the upload form rejects an attachment', async () => {
  vi.resetModules();
  const { uploadNodeFile, updateNodePropertiesInBackend } = await import('@/features/nodes/nodePersistence');
  const { captureGraphRevision, resetPersistence, getPersistenceState } = await import('@/features/flow/persistenceState');
  resetPersistence();
  captureGraphRevision(new Response('{}', { headers: { ETag: '"10"' } }));
  const mock = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ error: 'Invalid input attachment' }), { status: 422 }))
    .mockResolvedValueOnce(new Response('{}', { headers: { ETag: '"11"' } }));
  try {
    await expect(uploadNodeFile('1', new File(['invalid'], 'bad.csv'), 'data')).rejects.toThrow('Invalid input attachment');
    await updateNodePropertiesInBackend('1', { label: 'Source' });
    expect(mock).toHaveBeenCalledTimes(2);
    expect(new Headers(mock.mock.calls[1][1]?.headers).get('If-Match')).toBe('"10"');
    expect(getPersistenceState().error).toBeNull();
  } finally { mock.mockRestore(); }
});

it.each(['/api/reusable-pipelines', '/api/reusable-pipelines/attach'])('keeps reusable validation failures local to the form: %s', async (path) => {
  vi.resetModules();
  const { apiFetch } = await import('@/lib/apiFetch');
  const { captureGraphRevision, resetPersistence, getPersistenceState } = await import('@/features/flow/persistenceState');
  resetPersistence();
  captureGraphRevision(new Response('{}', { headers: { ETag: '"10"' } }));
  const mock = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ error: 'Only one subpipeline level is supported.' }), { status: 422 }))
    .mockResolvedValueOnce(new Response('{}', { headers: { ETag: '"11"' } }));
  try {
    expect((await apiFetch(path, { method: 'POST' })).status).toBe(422);
    expect((await apiFetch('/api/graph/nodes/1/properties', { method: 'POST' })).ok).toBe(true);
    expect(new Headers(mock.mock.calls[1][1]?.headers).get('If-Match')).toBe('"10"');
    expect(getPersistenceState().error).toBeNull();
  } finally { mock.mockRestore(); }
});

it.each([false, true])('keeps authenticated saves and uploads synchronized through compressed responses (dedicated revision: %s)', async (dedicatedHeader) => {
  vi.resetModules();
  vi.stubEnv('VITE_AUTH_ENABLED', 'true');
  const { apiFetch, setAuthToken, setActiveWorkspaceId } = await import('@/lib/apiFetch');
  const { rememberGraphRead, acknowledgeGraphRead, persistenceEpoch, getPersistenceState } = await import('@/features/flow/persistenceState');
  setAuthToken('test-session');
  setActiveWorkspaceId('isolated-workspace');
  let serverRevision = 10;
  const graph = { nodes: [], edges: [] };
  const wireResponse = (compressed: boolean) => Response.json(graph, { headers: {
    ETag: `${compressed ? 'W/' : ''}"${serverRevision}"`,
    ...(dedicatedHeader ? { 'X-InLumen-Graph-Revision': String(serverRevision) } : {}),
  } });
  const initial = wireResponse(true);
  rememberGraphRead(graph, initial, persistenceEpoch());
  acknowledgeGraphRead(graph);
  const mock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
    const headers = new Headers(init?.headers);
    expect(headers.get('Authorization')).toBe('Bearer test-session');
    expect(headers.get('X-InLumen-Workspace-Id')).toBe('isolated-workspace');
    if (headers.get('If-Match') !== `"${serverRevision}"`) {
      return Response.json({ code: 'graph_conflict' }, { status: 409 });
    }
    serverRevision++;
    return wireResponse(serverRevision !== 12);
  });
  try {
    for (const path of ['/api/graph/nodes', '/api/graph/nodes/position', '/api/pipeline/versions/active', '/api/nodes/1/files', '/api/pipeline/versions/active', '/api/nodes/1/files/text', '/api/pipeline/versions/active']) {
      expect((await apiFetch(path, { method: 'POST' })).ok).toBe(true);
    }
    expect(serverRevision).toBe(17);
    expect(getPersistenceState().error).toBeNull();
  } finally { mock.mockRestore(); vi.unstubAllEnvs(); }
});

describe('request time limits', () => {
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  // A fetch that never answers until its signal aborts.
  const hangingFetch = () => vi.spyOn(globalThis, 'fetch').mockImplementation((_url, init) => new Promise((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => reject(new DOMException('The operation was aborted.', 'AbortError')));
  }));

  it('stops a request that gets no answer and says so in plain words', async () => {
    vi.resetModules();
    vi.useFakeTimers();
    const { apiFetch, REQUEST_TIMEOUT_MS, RequestTimeoutError } = await import('@/lib/apiFetch');
    hangingFetch();
    const request = apiFetch('/api/pipeline-runs/capabilities');
    const outcome = expect(request).rejects.toThrow('The server did not answer within 30 seconds. Check your connection and try again.');
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    await outcome;
    await expect(request).rejects.toBeInstanceOf(RequestTimeoutError);
  });

  it('keeps the AbortError when the caller stops the request', async () => {
    vi.resetModules();
    const { apiFetch } = await import('@/lib/apiFetch');
    hangingFetch();
    const controller = new AbortController();
    const request = apiFetch('/api/plugins', { signal: controller.signal });
    controller.abort();
    await expect(request).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('clears the timer once the server answers', async () => {
    vi.resetModules();
    vi.useFakeTimers();
    const { apiFetch } = await import('@/lib/apiFetch');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'));
    await expect(apiFetch('/api/plugins')).resolves.toBeInstanceOf(Response);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('limits reads only, with a longer limit for slow downloads', async () => {
    vi.resetModules();
    const { requestTimeoutFor, REQUEST_TIMEOUT_MS, LONG_REQUEST_TIMEOUT_MS } = await import('@/lib/apiFetch');
    // Writes: no limit, whatever the path.
    for (const [path, method] of [
      ['/simple_chat', 'POST'], ['/simple_chat/cancel', 'POST'], ['/agentic_generate_deployment_bundle', 'POST'],
      ['/api/pipeline/generation-runs', 'POST'], ['/api/pipeline/generation-runs/job-1/resume', 'POST'],
      ['/api/pipeline-runs', 'POST'], ['/api/graph/nodes/properties', 'POST'], ['/api/pipeline/graph', 'POST'],
      ['/api/pipeline/source', 'POST'], ['/api/nodes/7/files', 'POST'], ['/api/nodes/7/files', 'DELETE'],
      ['/api/nodes/7/secrets/KEY', 'PUT'],
    ]) expect(requestTimeoutFor(path, method), `${method} ${path}`).toBeNull();
    // Reads: the default, or the long limit for slow downloads.
    expect(requestTimeoutFor('/api/pipeline-runs/run-1/events')).toBe(REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/pipeline/generation-runs/job-1')).toBe(REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/chat/conversation', 'HEAD')).toBe(REQUEST_TIMEOUT_MS);
    for (const path of [
      '/api/pipeline/task-packages/download', '/api/task-package-template',
      '/api/pipeline-runs/run-1/outputs/a/b.csv', '/api/pipeline-runs/run-1/preview/a/b.csv',
      '/api/pipeline-runs/run-1/bundle', '/api/files/content', '/api/provenance/report',
    ]) expect(requestTimeoutFor(path), path).toBe(LONG_REQUEST_TIMEOUT_MS);
  });

  it('never aborts a POST without a limit asked for, and honours a per-call limit', async () => {
    vi.resetModules();
    vi.useFakeTimers();
    const { apiFetch, LONG_REQUEST_TIMEOUT_MS } = await import('@/lib/apiFetch');
    const fetchMock = hangingFetch();
    let settled = false;
    void apiFetch('/api/pipeline/generation-runs', { method: 'POST', body: '{}' })
      .catch(() => undefined).finally(() => { settled = true; });
    await vi.advanceTimersByTimeAsync(LONG_REQUEST_TIMEOUT_MS * 4);
    expect(settled).toBe(false);
    expect(fetchMock.mock.calls[0][1]?.signal).toBeUndefined();
    expect(vi.getTimerCount()).toBe(0);
    const short = apiFetch('/simple_chat', { method: 'POST' }, { timeoutMs: 2000 });
    const outcome = expect(short).rejects.toThrow('within 2 seconds');
    await vi.advanceTimersByTimeAsync(2000);
    await outcome;
  });

  it('keeps the caller able to stop the body read after the headers arrived', async () => {
    vi.resetModules();
    vi.useFakeTimers();
    const { apiFetch } = await import('@/lib/apiFetch');
    let sent: AbortSignal | undefined;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
      sent = init?.signal ?? undefined;
      return new Response('{}');
    });
    const controller = new AbortController();
    await apiFetch('/api/pipeline-runs/run-1/outputs/big.csv', { signal: controller.signal });
    expect(vi.getTimerCount()).toBe(0);
    expect(sent?.aborted).toBe(false);
    controller.abort();
    expect(sent?.aborted).toBe(true);
  });

  it('combines signals without a lasting listener when AbortSignal.any is missing', async () => {
    vi.resetModules();
    const { combineSignals } = await import('@/lib/apiFetch');
    const any = AbortSignal.any;
    // @ts-expect-error: simulate an older browser
    AbortSignal.any = undefined;
    try {
      const caller = new AbortController();
      const own = new AbortController();
      const add = vi.spyOn(caller.signal, 'addEventListener');
      const combined = combineSignals(caller.signal, own.signal);
      expect(add).toHaveBeenCalledWith('abort', expect.any(Function), { once: true });
      own.abort();
      expect(combined.aborted).toBe(true);
      const second = combineSignals(caller.signal, new AbortController().signal);
      caller.abort('stopped');
      expect(second.reason).toBe('stopped');
    } finally {
      AbortSignal.any = any;
    }
  });
});

describe("withErrorReference", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    vi.unstubAllEnvs();
    globalThis.fetch = originalFetch;
  });

  const jsonError = (body: unknown, status = 500, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), {
      status,
      statusText: "Internal Server Error",
      headers: { "Content-Type": "application/json", ...headers },
    });

  it("adds the first 8 characters of the request id to the error", async () => {
    const { withErrorReference } = await import("@/lib/apiFetch");
    const response = await withErrorReference(jsonError({
      error: "Could not save the pipeline.",
      code: "internal_error",
      request_id: "0123456789abcdef0123456789abcdef",
    }));

    expect(response.status).toBe(500);
    expect(response.statusText).toBe("Internal Server Error");
    expect(await response.json()).toEqual({
      error: "Could not save the pipeline. (Reference: 01234567)",
      code: "internal_error",
      request_id: "0123456789abcdef0123456789abcdef",
    });
  });

  it("uses the X-Request-ID header when the body has no request id", async () => {
    const { withErrorReference } = await import("@/lib/apiFetch");
    const response = await withErrorReference(jsonError(
      { error: "Service unavailable" },
      503,
      { "X-Request-ID": "fedcba9876543210", "Content-Length": "22" },
    ));

    expect(await response.json()).toEqual({ error: "Service unavailable. (Reference: fedcba98)" });
    expect(response.headers.get("X-Request-ID")).toBe("fedcba9876543210");
    expect(response.headers.get("Content-Length")).toBeNull();
  });

  it("returns validation answers (status below 500) and other answers unchanged", async () => {
    const { withErrorReference } = await import("@/lib/apiFetch");
    const ok = new Response(JSON.stringify({ error: "x", request_id: "abc" }), {
      status: 200, headers: { "Content-Type": "application/json" },
    });
    const text = new Response("Bad gateway", { status: 502, headers: { "X-Request-ID": "abc123" } });
    const noId = jsonError({ error: "Failed." });
    const objectError = jsonError({ error: { message: "Failed." }, request_id: "abc123" });
    const brokenJson = new Response("{", { status: 500, headers: { "Content-Type": "application/json" } });
    const validation = [400, 404, 409, 422].map((status) => jsonError(
      { error: "The name is already used.", code: "conflict", request_id: "0123456789" }, status,
    ));

    for (const response of [ok, text, noId, objectError, brokenJson, ...validation]) {
      expect(await withErrorReference(response)).toBe(response);
    }
  });

  it("does not add the reference twice", async () => {
    const { withErrorReference } = await import("@/lib/apiFetch");
    const first = await withErrorReference(jsonError({ error: "Failed.", request_id: "0123456789" }));
    const second = await withErrorReference(first);

    expect(second).toBe(first);
    expect((await second.json()).error).toBe("Failed. (Reference: 01234567)");
  });

  it("shows the reference in the message of a failed apiFetch call", async () => {
    vi.stubEnv("VITE_AUTH_ENABLED", "false");
    globalThis.fetch = vi.fn().mockResolvedValue(jsonError(
      { error: "Run failed.", code: "internal_error", request_id: "a1b2c3d4e5f6" },
      500,
      { "X-Request-ID": "a1b2c3d4e5f6" },
    ));
    const { apiFetch } = await import("@/lib/apiFetch");

    const response = await apiFetch("https://example.test/api/pipeline-runs");
    const payload = await response.json();

    expect(response.ok).toBe(false);
    expect(payload.error).toBe("Run failed. (Reference: a1b2c3d4)");
  });
});
