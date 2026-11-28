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

  it('gives long calls a longer limit or none', async () => {
    vi.resetModules();
    const { requestTimeoutFor, REQUEST_TIMEOUT_MS, LONG_REQUEST_TIMEOUT_MS } = await import('@/lib/apiFetch');
    expect(requestTimeoutFor('/simple_chat', 'POST')).toBeNull();
    expect(requestTimeoutFor('/simple_chat/cancel', 'POST')).toBe(REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/agentic_generate_deployment_bundle', 'POST')).toBeNull();
    expect(requestTimeoutFor('/api/pipeline/generate-scripts', 'POST')).toBeNull();
    expect(requestTimeoutFor('/api/nodes/7/generate-script', 'POST')).toBeNull();
    expect(requestTimeoutFor('/api/pipeline/design-from-artifact', 'POST')).toBeNull();
    expect(requestTimeoutFor('/api/nodes/7/files', 'POST')).toBe(LONG_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/nodes/7/files', 'DELETE')).toBe(REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/pipeline/task-packages/import', 'POST')).toBe(LONG_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/pipeline-runs/run-1/outputs/a/b.csv')).toBe(LONG_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/pipeline-runs/run-1/events')).toBe(REQUEST_TIMEOUT_MS);
    expect(requestTimeoutFor('/api/chat/conversation')).toBe(REQUEST_TIMEOUT_MS);
  });

  it('does not limit a call without a time limit, and honours a per-call override', async () => {
    vi.resetModules();
    vi.useFakeTimers();
    const { apiFetch, REQUEST_TIMEOUT_MS } = await import('@/lib/apiFetch');
    const fetchMock = hangingFetch();
    let settled = false;
    void apiFetch('/simple_chat', { method: 'POST' }).catch(() => undefined).finally(() => { settled = true; });
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS * 20);
    expect(settled).toBe(false);
    expect(fetchMock.mock.calls[0][1]?.signal).toBeUndefined();
    const short = apiFetch('/simple_chat', { method: 'POST' }, { timeoutMs: 2000 });
    const outcome = expect(short).rejects.toThrow('within 2 seconds');
    await vi.advanceTimersByTimeAsync(2000);
    await outcome;
  });
});
