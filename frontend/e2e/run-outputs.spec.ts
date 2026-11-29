import { test, expect } from '@playwright/test';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, openLibraryTab, step } from './helpers/standin';

const graph = {
  nodes: [step('1', 'source', 'Input', 100, 120), step('2', 'task', 'Clean', 400, 120), step('3', 'destination', 'Output', 700, 120)],
  edges: [
    { id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'input' },
    { id: 'e2', source: '2', target: '3', sourceHandle: 'output', targetHandle: 'data' },
  ],
};

const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

const run = (id: string, status: string, extra: Record<string, unknown> = {}) => ({
  schema_version: 'inlumen.pipeline-run@1', run_id: id, status, engine: 'dagster', execution_mode: 'local',
  snapshot: { snapshot_id: `snap-${id}`, graph_sha256: 'abc', pipeline_version: 'main', node_count: 3, edge_count: 2 },
  created_at: minutesAgo(5), updated_at: minutesAgo(4), started_at: minutesAgo(5), finished_at: minutesAgo(4),
  event_cursor: 0, progress: { phase: 'completed', admitted_at: minutesAgo(5), observed_at: new Date().toISOString() },
  ...extra,
});

const finished = run('run-finished', 'succeeded', { result: { status: 'succeeded', outputs: [
  { path: 'outputs/3/summary.csv', filename: 'summary.csv', content_type: 'text/csv', size_bytes: 42, source_node: '3', node_label: 'Output', output_role: 'final' },
  { path: 'outputs/2/cleaned.json', filename: 'cleaned.json', content_type: 'application/json', size_bytes: 30, source_node: '2', node_label: 'Clean', output_role: 'intermediate' },
] } });

const failed = run('run-failed', 'failed', {
  created_at: minutesAgo(2),
  error: { code: 'step_failed', message: 'Step Clean failed: column "price" is missing.' },
  result: { status: 'failed', outputs: [] },
});

function installRunApi(page: Parameters<typeof installStandinApi>[0], runs: () => Record<string, unknown>[], onStart?: (body: Record<string, unknown>) => Record<string, unknown>) {
  return installStandinApi(page, {
    graph,
    extra: async (route, path, method) => {
      if (path === '/api/pipeline-runs/capabilities') {
        await route.fulfill({ json: { background_runs: true, execution_available: true, adapter: 'dagster', execution_mode: 'local', max_outstanding_runs: 4, outstanding_run_count: 0, available_run_slots: 4, summary_persistence: true } });
      } else if (path === '/api/pipeline-runs/workload') {
        await route.fulfill({ json: { outstanding_runs: 0, max_outstanding_runs: 50, worker_available: true, active_runs: 0, max_active_runs: 2, queued_runs: 0 } });
      } else if (path === '/api/pipeline-runs' && method === 'POST' && onStart) {
        await route.fulfill({ json: onStart(route.request().postDataJSON()) });
      } else if (path === '/api/pipeline-runs') {
        await route.fulfill({ json: { runs: runs() } });
      } else if (path.endsWith('/events')) {
        await route.fulfill({ json: { events: [], next_cursor: 0 } });
      } else if (path === '/api/pipeline-runs/run-finished/preview/outputs/3/summary.csv') {
        await route.fulfill({ json: { kind: 'table', path: 'outputs/3/summary.csv', filename: 'summary.csv', content_type: 'text/csv', size_bytes: 42,
          columns: [{ name: 'city', type: 'string' }, { name: 'count', type: 'integer' }], rows: [['Oslo', '12'], ['Trondheim', '7']] } });
      } else if (path === '/api/pipeline-runs/run-finished/preview/outputs/2/cleaned.json') {
        await route.fulfill({ json: { kind: 'json', path: 'outputs/2/cleaned.json', filename: 'cleaned.json', content_type: 'application/json', size_bytes: 30,
          value: { rows_kept: 19, rows_dropped: 1 } } });
      } else if (path.startsWith('/api/pipeline-runs/')) {
        const id = decodeURIComponent(path.split('/')[3]);
        const record = runs().find((item) => item.run_id === id);
        await route.fulfill(record ? { json: record } : { status: 404, json: { error: 'not found' } });
      } else {
        return false;
      }
      return true;
    },
  });
}

test('the output viewer of a finished run shows a table and a JSON result', async ({ page }) => {
  await installRunApi(page, () => [finished]);
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await expect(page.getByText('Intermediate step outputs (1)')).toBeVisible();
  await page.getByTitle('Open summary.csv').click();
  const viewer = page.getByRole('dialog');
  await expect(viewer.getByRole('heading', { name: 'summary.csv' })).toBeVisible();
  await expect(viewer.getByRole('columnheader', { name: /city/ })).toBeVisible();
  await expect(viewer.getByRole('cell', { name: 'Trondheim' })).toBeVisible();
  await viewer.getByRole('complementary', { name: 'Run outputs' }).getByRole('button', { name: /cleaned\.json/ }).click();
  await expect(viewer.getByRole('heading', { name: 'cleaned.json' })).toBeVisible();
  await expect(viewer).toContainText('rows_kept');
  await expect(viewer).toContainText('19');
  await page.keyboard.press('Escape');
  await expect(viewer).toBeHidden();
});

test('a failed run explains what went wrong and can be resumed from the failed step', async ({ page }) => {
  const starts: Record<string, unknown>[] = [];
  let runs: Record<string, unknown>[] = [failed, finished];
  await installRunApi(page, () => runs, (body) => {
    starts.push(body);
    const resumed = run('run-resumed', 'running', { created_at: new Date().toISOString(), finished_at: null,
      progress: { phase: 'running', admitted_at: new Date().toISOString(), observed_at: new Date().toISOString(), active_node_name: 'Clean' } });
    runs = [resumed, ...runs];
    return resumed;
  });
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await expect(page.getByText('What went wrong', { exact: true })).toBeVisible();
  await expect(page.getByText('Step Clean failed: column "price" is missing.')).toBeVisible();
  const resume = page.getByRole('button', { name: 'Resume from failed step', exact: true });
  await expect(resume).toBeEnabled();
  await resume.click();
  await expect.poll(() => starts.length).toBe(1);
  expect(starts[0]).toMatchObject({ cache: 'reuse' });
  expect(String(starts[0].idempotency_key || '')).not.toBe('');
  // The panel follows the new run; the failure of the earlier run is no longer shown.
  await expect(page.getByText('Run details and technical logs')).toBeVisible();
  await expect(page.getByText('run-resumed', { exact: true })).toBeAttached();
  await expect(page.getByText('What went wrong', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Run current pipeline', exact: true })).toBeVisible();
});
