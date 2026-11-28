import { test, expect } from '@playwright/test';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, openLibraryTab, step, testModel } from './helpers/standin';

const graph = {
  nodes: [step('1', 'source', 'Input', 100, 120), step('2', 'task', 'Clean', 400, 120), step('3', 'destination', 'Output', 700, 120)],
  edges: [
    { id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'input' },
    { id: 'e2', source: '2', target: '3', sourceHandle: 'output', targetHandle: 'data' },
  ],
};

const preflight = {
  scope: 'missing_changed', nodes: [], node_count: 3, target_flow_ids: ['2'], target_count: 1,
  selected_flow_ids: [], reusable_flow_ids: [], reused_count: 0, replacement_flow_ids: [], replacement_count: 0,
  protected_flow_ids: [], protected_count: 0, sample_data: { has_sample_data: false },
};

test('a 5xx answer when code generation starts is shown to the user', async ({ page }) => {
  let starts = 0;
  await installStandinApi(page, {
    graph,
    models: [testModel],
    extra: async (route, path, method) => {
      if (path === '/api/pipeline/generation-preflight') {
        await route.fulfill({ json: preflight });
      } else if (path === '/api/pipeline/generation-runs' && method === 'POST') {
        starts++;
        await route.fulfill({ status: 503, json: { error: 'The code generation service is not available.' } });
      } else if (path === '/api/pipeline/generation-runs') {
        await route.fulfill({ json: { runs: [] } });
      } else {
        return false;
      }
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await page.getByRole('button', { name: 'Generate runtime code', exact: true }).click();
  const generate = page.getByRole('button', { name: 'Generate and attach' });
  await expect(generate).toBeEnabled();
  await generate.click();
  await expect(page.getByText('Script generation failed', { exact: true })).toBeVisible();
  await expect(page.getByText(/The code generation service is not available/)).toBeVisible();
  expect(starts).toBe(1);
  // The user can try again.
  await expect(generate).toBeEnabled();
});

test('a 5xx answer when a deployment bundle is built is shown to the user', async ({ page }) => {
  await installStandinApi(page, { graph });
  await page.route('**/agentic_generate_dockerfiles', (route) => route.fulfill({
    status: 502, json: { error: 'The bundle service did not answer.' },
  }));
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await page.getByRole('button', { name: 'Build Dagster bundle' }).click();
  await expect(page.getByText('The bundle service did not answer.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Build Dagster bundle' })).toBeEnabled();
  await expect(page.getByRole('link', { name: 'Download Dagster bundle' })).toHaveCount(0);
});

test('a 5xx answer when a run starts is shown to the user', async ({ page }) => {
  await installStandinApi(page, {
    graph,
    extra: async (route, path, method) => {
      if (path === '/api/pipeline-runs/capabilities') {
        await route.fulfill({ json: { background_runs: true, execution_available: true, adapter: 'dagster', execution_mode: 'local', max_outstanding_runs: 4, outstanding_run_count: 0, available_run_slots: 4, summary_persistence: true } });
      } else if (path === '/api/pipeline-runs/workload') {
        await route.fulfill({ json: { outstanding_runs: 0, max_outstanding_runs: 50, worker_available: true, active_runs: 0, max_active_runs: 2, queued_runs: 0 } });
      } else if (path === '/api/pipeline-runs' && method === 'POST') {
        await route.fulfill({ status: 500, json: { error: 'The runner could not create a snapshot.' } });
      } else if (path === '/api/pipeline-runs') {
        await route.fulfill({ json: { runs: [] } });
      } else {
        return false;
      }
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  const start = page.getByRole('button', { name: 'Run current pipeline', exact: true });
  await expect(start).toBeEnabled();
  await start.click();
  await expect(page.getByText('The runner could not create a snapshot.')).toBeVisible();
  await expect(start).toBeEnabled();
});
