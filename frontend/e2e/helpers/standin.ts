import type { Page, Route } from '@playwright/test';

export type StandinNode = { id: string; type: string; position: { x: number; y: number }; data: Record<string, unknown> };
export type StandinEdge = { id: string; source: string; target: string; sourceHandle?: string; targetHandle?: string };
export type StandinGraph = { nodes: StandinNode[]; edges: StandinEdge[] };

/** Handles one request; return true when the route was fulfilled. */
export type ExtraHandler = (route: Route, path: string, method: string) => Promise<boolean> | boolean;

export const step = (id: string, type: string, label: string, x = 120, y = 120): StandinNode =>
  ({ id, type: 'custom', position: { x, y }, data: { type, label } });

export const testModel = { id: 'test-config', name: 'Test model', provider: 'openrouter', model: 'test/model', codegen_model: 'test/codegen', has_api_key: true };

/**
 * A small stand-in for the inLUMEN API that keeps one graph with a revision.
 * Graph writes replace the graph and move the revision on, so a reload or an
 * undo reads back what was written. `extra` sees every request first.
 */
export async function installStandinApi(page: Page, options: {
  graph?: StandinGraph;
  extra?: ExtraHandler;
  models?: Record<string, unknown>[];
} = {}) {
  const state = {
    graph: options.graph ?? { nodes: [], edges: [] } as StandinGraph,
    revision: 1,
    writes: [] as { path: string; body: unknown }[],
    restores: [] as { direction: string; graph: StandinGraph }[],
  };
  const etag = () => ({ ETag: `"${state.revision}"` });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    if (options.extra && await options.extra(route, path, method)) return;
    if (path === '/api/node-definitions') {
      // The library uses its built-in core definitions.
      return route.fulfill({ status: 404, json: { error: 'not found' } });
    }
    if (path === '/api/pipeline/graph' && method === 'GET') {
      return route.fulfill({ json: { ...state.graph, updated_at: `2026-01-0${Math.min(state.revision, 9)}` }, headers: etag() });
    }
    if (path === '/api/pipeline/graph' && method === 'POST') {
      const body = route.request().postDataJSON();
      state.writes.push({ path, body });
      if (body?.graph?.nodes) state.graph = { nodes: body.graph.nodes, edges: body.graph.edges ?? [] };
      state.revision++;
      return route.fulfill({ json: { ok: true }, headers: etag() });
    }
    if (path === '/api/pipeline/history/restore' && method === 'POST') {
      const body = route.request().postDataJSON();
      state.restores.push({ direction: body.direction, graph: body.graph });
      state.graph = { nodes: body.graph.nodes, edges: body.graph.edges ?? [] };
      state.revision++;
      return route.fulfill({ json: { ok: true }, headers: etag() });
    }
    if (path === '/api/pipeline/updated-at') {
      return route.fulfill({ json: { updated_at: `2026-01-0${Math.min(state.revision, 9)}` } });
    }
    if (path === '/api/chatbot-configs') {
      return route.fulfill({ json: { configs: options.models ?? [] } });
    }
    if (path === '/api/plugins') return route.fulfill({ json: { plugins: [], can_manage: false } });
    if (method !== 'GET') {
      state.writes.push({ path, body: route.request().postData() });
      if (path.startsWith('/api/graph/') || path.startsWith('/api/pipeline/')) state.revision++;
      return route.fulfill({ json: { ok: true, version: { uid: 'main', name: 'Main' } }, headers: etag() });
    }
    return route.fulfill({ json: { configs: [], runs: [], versions: [], plugins: [], pipelines: [], events: [], next_cursor: 0 } });
  });
  return state;
}

/** Open the library panel and one of its tabs. */
export async function openLibraryTab(page: Page, tab: 'Lab' | 'Overview' | 'Run') {
  const library = page.getByRole('button', { name: 'Library', exact: true });
  if (await library.getAttribute('aria-pressed') !== 'true') await library.click();
  await page.getByRole('tab', { name: tab, exact: true }).click();
}
