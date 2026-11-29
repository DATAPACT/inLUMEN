import { test, expect, type Page } from '@playwright/test';
import JSZip from 'jszip';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, step, testModel, type StandinGraph } from './helpers/standin';

// The canvas before each import: two connected steps.
const before = (): StandinGraph => ({
  nodes: [step('1', 'source', 'Earlier source', 100, 120), step('2', 'task', 'Earlier task', 420, 120)],
  edges: [{ id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'input' }],
});

// What the backend builds from the imported file.
const design = (prefix: string): StandinGraph => ({
  nodes: [
    step('10', 'source', `${prefix} input`, 100, 300),
    step('11', 'task', `${prefix} step`, 400, 300),
    step('12', 'destination', `${prefix} output`, 700, 300),
  ],
  edges: [
    { id: 'i1', source: '10', target: '11', sourceHandle: 'data', targetHandle: 'input' },
    { id: 'i2', source: '11', target: '12', sourceHandle: 'output', targetHandle: 'data' },
  ],
});

const canvasLabels = (page: Page) => page.locator('#canvas-panel .react-flow__node');

async function importFile(page: Page, file: { name: string; mimeType: string; buffer: Buffer }) {
  await page.locator('input[type="file"][accept*=".zip"][accept*=".yaml"]').setInputFiles(file);
}

/** Undo from the import message, then check that the earlier canvas is back and saved. */
async function undoAndExpectEarlierCanvas(page: Page, state: Awaited<ReturnType<typeof installStandinApi>>) {
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByText('Undo applied', { exact: true })).toBeVisible();
  await expect(canvasLabels(page)).toHaveCount(2);
  await expect(canvasLabels(page).filter({ hasText: 'Earlier source' })).toHaveCount(1);
  await expect(canvasLabels(page).filter({ hasText: 'Earlier task' })).toHaveCount(1);
  await expect(page.locator('#canvas-panel .react-flow__edge')).toHaveCount(1);
  await expect.poll(() => state.restores.length).toBe(1);
  expect(state.restores[0].direction).toBe('undo');
  expect(state.restores[0].graph.nodes.map((node) => node.id).sort()).toEqual(['1', '2']);
  // The stand-in now holds the earlier graph, so a reload shows it too.
  await page.reload();
  await expect(canvasLabels(page)).toHaveCount(2);
  await expect(canvasLabels(page).filter({ hasText: 'Earlier task' })).toHaveCount(1);
}

test('a bundle ZIP replaces the canvas and Undo brings the earlier canvas back', async ({ page }) => {
  const uploads: string[] = [];
  const state = await installStandinApi(page, {
    graph: before(),
    extra: async (route, path) => {
      if (path !== '/api/pipeline/design-from-artifact') return false;
      uploads.push(route.request().headers()['content-type'] || '');
      await route.fulfill({ json: { kind: 'inlumen-bundle', project: design('Bundle'), notes: ['Read from bundle-manifest.json.'], step_count: 3, connection_count: 2 } });
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  const bundle = new JSZip();
  bundle.file('bundle-manifest.json', JSON.stringify({ schema_version: 'inlumen.deployment-bundle@1', nodes: [] }));
  bundle.file('README.md', 'Bundle for the browser test.');
  await importFile(page, { name: 'pipeline-bundle.zip', mimeType: 'application/zip', buffer: await bundle.generateAsync({ type: 'nodebuffer' }) });
  await expect(page.getByText('Design imported from inLUMEN bundle', { exact: true })).toBeVisible();
  await expect(page.getByText(/3 steps and 2 connections\..*It replaced 2 steps\./)).toBeVisible();
  await expect(canvasLabels(page)).toHaveCount(3);
  await expect(canvasLabels(page).filter({ hasText: 'Bundle step' })).toHaveCount(1);
  expect(uploads[0]).toContain('multipart/form-data');
  await undoAndExpectEarlierCanvas(page, state);
});

test('an Argo workflow replaces the canvas and Undo brings the earlier canvas back', async ({ page }) => {
  const state = await installStandinApi(page, {
    graph: before(),
    extra: async (route, path) => {
      if (path !== '/api/pipeline/design-from-artifact') return false;
      await route.fulfill({ json: { kind: 'argo-workflow', project: design('Argo'), notes: [], step_count: 3, connection_count: 2 } });
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  const workflow = 'apiVersion: argoproj.io/v1alpha1\nkind: Workflow\nmetadata:\n  name: browser-test\nspec:\n  entrypoint: main\n';
  await importFile(page, { name: 'workflow.yaml', mimeType: 'application/x-yaml', buffer: Buffer.from(workflow) });
  await expect(page.getByText('Design imported from Argo workflow', { exact: true })).toBeVisible();
  await expect(canvasLabels(page).filter({ hasText: 'Argo step' })).toHaveCount(1);
  await expect(canvasLabels(page)).toHaveCount(3);
  await undoAndExpectEarlierCanvas(page, state);
});

test('a ZIP of code asks first, lists the files, and Undo brings the earlier canvas back', async ({ page }) => {
  const consents: boolean[] = [];
  const state = await installStandinApi(page, {
    graph: before(),
    models: [testModel],
    extra: async (route, path) => {
      if (path !== '/api/pipeline/design-from-artifact') return false;
      const consent = (route.request().postData() || '').includes('name="consent"');
      consents.push(consent);
      await route.fulfill({ json: consent
        ? { kind: 'code-zip', project: design('Code'), notes: ['Inferred by the model.'], step_count: 3, connection_count: 2, source_files: [] }
        : {
          kind: 'code-zip', needs_model: true, name: 'analysis.zip', total_chars: 2400,
          files_to_send: [
            { path: 'analysis/clean.py', part: 'whole file', chars: 1800 },
            { path: 'analysis/data.csv', part: 'first line only', chars: 40 },
          ],
          files_not_sent: [{ path: 'analysis/model.bin', size_bytes: 1048576 }],
        } });
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  const code = new JSZip();
  code.file('analysis/clean.py', 'import csv\n');
  code.file('analysis/data.csv', 'a,b\n1,2\n');
  await importFile(page, { name: 'analysis.zip', mimeType: 'application/zip', buffer: await code.generateAsync({ type: 'nodebuffer' }) });
  const dialog = page.getByTestId('code-import-consent');
  await expect(dialog.getByRole('heading', { name: 'Build a design from this code?' })).toBeVisible();
  await expect(dialog).toContainText('analysis/clean.py');
  await expect(dialog).toContainText('analysis/data.csv');
  await expect(dialog).toContainText('first line only');
  await expect(dialog).toContainText('analysis/model.bin');
  // Nothing was built or saved before the user agreed.
  expect(consents).toEqual([false]);
  await expect(canvasLabels(page)).toHaveCount(2);
  await dialog.getByRole('button', { name: 'Send and build design' }).click();
  await expect(dialog).toBeHidden();
  expect(consents).toEqual([false, true]);
  await expect(page.getByText('Design imported from code', { exact: true })).toBeVisible();
  await expect(canvasLabels(page)).toHaveCount(3);
  await undoAndExpectEarlierCanvas(page, state);
});
