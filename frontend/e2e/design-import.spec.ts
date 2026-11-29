import { test, expect, type Page, type Route } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import JSZip from 'jszip';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, step, testModel, type StandinGraph, type StandinNode } from './helpers/standin';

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

const bundleZip = async () => {
  const bundle = new JSZip();
  bundle.file('bundle-manifest.json', JSON.stringify({ schema_version: 'inlumen.deployment-bundle@3', nodes: [] }));
  return { name: 'pipeline-bundle.zip', mimeType: 'application/zip', buffer: await bundle.generateAsync({ type: 'nodebuffer' }) };
};

test('a bundle with a secret parameter names the step to complete and shows the secret as not entered', async ({ page }) => {
  const state = await installStandinApi(page, {
    graph: before(),
    extra: async (route, path) => {
      if (path === '/api/nodes/11/secrets') {
        await route.fulfill({ json: { configured: [] } });
        return true;
      }
      if (path !== '/api/pipeline/design-from-artifact') return false;
      const project = design('Bundle');
      project.nodes[1].data = { ...project.nodes[1].data, param: { threshold: 2 } };
      await route.fulfill({ json: {
        kind: 'inlumen-bundle', project, notes: [], step_count: 3, connection_count: 2,
        secrets_to_enter: [{ node_id: '11', label: 'Bundle step', names: ['api_token'] }],
      } });
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  await importFile(page, await bundleZip());
  await expect(page.getByText(/Enter the secret parameters again before a run: Bundle step \(api_token\)\./)).toBeVisible();
  // The saved step declares the secret, without a value.
  const saved = state.writes.find((write) => write.path === '/api/pipeline/graph') as { body: { graph: StandinGraph } } | undefined;
  const task = saved?.body.graph.nodes.find((node) => node.id === '11');
  expect(task?.data.secret_params).toEqual(['api_token']);
  expect(task?.data.param).toEqual({ threshold: 2, api_token: '' });
  await canvasLabels(page).filter({ hasText: 'Bundle step' }).click();
  await expect(page.getByText('Required, not entered', { exact: true })).toBeVisible();
});

// Saved versions on the stand-in, as the backend keeps them: Main holds A,
// the saved version "saved-1" holds the canvas of before(), which is open.
const mainContent = (): StandinGraph => ({ nodes: [step('7', 'source', 'Main source', 100, 120)], edges: [] });
const SAVED = { uid: 'saved-1', name: 'Order summary example' };

function versionStore(options: { active?: string; failActiveSave?: () => boolean } = {}) {
  const store = {
    versions: { main: mainContent(), [SAVED.uid]: before() } as Record<string, StandinGraph>,
    active: options.active ?? SAVED.uid,
    writes: [] as { route: string; uid: string; status: number }[],
    overviewReads: 0,
    // Set after installStandinApi: replaces the live graph, as a version restore does.
    setLive: (graph: StandinGraph) => { void graph; },
  };
  const labels = (graph: StandinGraph) => graph.nodes.map((node) => String(node.data.label)).sort();
  const handler = async (route: Route, path: string, method: string) => {
    if (path === '/api/pipeline/versions/active' && method === 'POST') {
      const body = route.request().postDataJSON();
      if (options.failActiveSave?.()) {
        store.writes.push({ route: 'active', uid: body.uid, status: 500 });
        await route.fulfill({ status: 500, json: { error: 'Internal server error' } });
        return true;
      }
      // As the backend: only the active version follows the canvas.
      if (body.uid !== store.active) {
        store.writes.push({ route: 'active', uid: body.uid, status: 409 });
        await route.fulfill({ status: 409, json: { error: 'This version is no longer the active version.', code: 'inactive_version', active_version_uid: store.active } });
        return true;
      }
      store.versions[body.uid] = { nodes: body.graph.nodes, edges: body.graph.edges ?? [] };
      store.writes.push({ route: 'active', uid: body.uid, status: 200 });
      await route.fulfill({ json: { version: { uid: body.uid, name: body.name } } });
      return true;
    }
    if (path === '/api/pipeline/versions/main' && method === 'POST') {
      const body = route.request().postDataJSON();
      store.versions.main = { nodes: body.graph.nodes, edges: body.graph.edges ?? [] };
      store.active = 'main';
      store.setLive(store.versions.main);
      store.writes.push({ route: 'main', uid: 'main', status: 200 });
      await route.fulfill({ json: { version: { uid: 'main', name: 'Main' } } });
      return true;
    }
    if (path === '/api/pipeline/versions/graph' && method === 'GET') {
      const uid = new URL(route.request().url()).searchParams.get('uid') || '';
      await route.fulfill({ json: { version: { uid }, graph: store.versions[uid] } });
      return true;
    }
    if (path === '/api/pipeline/versions/restore' && method === 'POST') {
      const uid = route.request().postDataJSON().uid;
      store.active = uid;
      store.setLive(store.versions[uid]);
      store.writes.push({ route: 'restore', uid, status: 200 });
      await route.fulfill({ json: { version: { uid, name: uid === 'main' ? 'Main' : SAVED.name }, graph: store.versions[uid] } });
      return true;
    }
    if (path === '/api/pipeline/graph' && method === 'POST') store.active = 'main'; // a whole-graph save makes Main active
    if (path === '/api/pipeline/overview' && method === 'GET') {
      store.overviewReads += 1;
      await route.fulfill({ json: { version: store.active === 'main' ? 'Main' : SAVED.name, description: '', active_version_uid: store.active } });
      return true;
    }
    return false;
  };
  return { store, handler, labels };
}

/** Moves the first step a little: an edit that the autosave writes into the active version. */
async function dragFirstStep(page: Page) {
  const node = canvasLabels(page).first();
  await node.click();
  await page.waitForTimeout(400); // the Inspector resize and viewport fit settle first
  const box = await node.boundingBox();
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2);
  await page.mouse.down();
  await page.mouse.move(box!.x + box!.width / 2 + 60, box!.y + box!.height / 2 + 30, { steps: 5 });
  await page.mouse.up();
}

const openSavedVersion = () => ({ ...before(), pipeline: { active_version_uid: SAVED.uid, active_version_name: SAVED.name } }) as StandinGraph;

test('an import while a saved version is open leaves it unchanged, and Undo gives Main back its content', async ({ page }) => {
  const { store, handler, labels } = versionStore();
  const state = await installStandinApi(page, {
    graph: openSavedVersion(),
    extra: async (route, path, method) => {
      if (await handler(route, path, method)) return true;
      if (path !== '/api/pipeline/design-from-artifact') return false;
      await route.fulfill({ json: { kind: 'inlumen-bundle', project: design('Bundle'), notes: [], step_count: 3, connection_count: 2 } });
      return true;
    },
  });
  store.setLive = (graph) => { state.graph = graph; state.revision++; };
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  await importFile(page, await bundleZip());
  await expect(page.getByText('Design imported from inLUMEN bundle', { exact: true })).toBeVisible();
  // The import is saved as the working state (Main), never into the open saved version.
  await expect.poll(() => labels(store.versions.main), { timeout: 5000 }).toEqual(['Bundle input', 'Bundle output', 'Bundle step']);
  expect(store.writes.filter((write) => write.uid === SAVED.uid && write.route === 'active')).toEqual([]);

  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByText('Undo applied', { exact: true })).toBeVisible();
  // The saved version is open again, Main holds A again, and the saved version was never written.
  await expect(canvasLabels(page).filter({ hasText: 'Earlier task' })).toHaveCount(1);
  await page.waitForTimeout(1500); // no later autosave may undo this
  expect(labels(store.versions.main)).toEqual(['Main source']);
  expect(labels(store.versions[SAVED.uid])).toEqual(['Earlier source', 'Earlier task']);
  expect(store.active).toBe(SAVED.uid);
  expect(store.writes.filter((write) => write.uid === SAVED.uid && write.route === 'active')).toEqual([]);
});

test('an autosave refused for a version that is no longer active reads the overview instead of writing again', async ({ page }) => {
  const { store, handler, labels } = versionStore();
  await installStandinApi(page, { graph: openSavedVersion(), extra: handler });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  store.active = 'main'; // another write made Main active; the canvas does not know yet
  await dragFirstStep(page);
  await expect.poll(() => store.overviewReads, { timeout: 5000 }).toBeGreaterThan(0);
  await page.waitForTimeout(1200);
  expect(store.writes.filter((write) => write.route === 'active').map((write) => `${write.uid}:${write.status}`)).toEqual(['saved-1:409']);
  expect(labels(store.versions[SAVED.uid])).toEqual(['Earlier source', 'Earlier task']);
});

test('when the edits before an import cannot be saved, the import stops and nothing changes', async ({ page }) => {
  let fail = true;
  const { store, handler } = versionStore({ failActiveSave: () => fail });
  const state = await installStandinApi(page, {
    graph: openSavedVersion(),
    extra: async (route, path, method) => {
      if (await handler(route, path, method)) return true;
      if (path !== '/api/pipeline/design-from-artifact') return false;
      await route.fulfill({ json: { kind: 'inlumen-bundle', project: design('Bundle'), notes: [], step_count: 3, connection_count: 2 } });
      return true;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  await dragFirstStep(page);
  await importFile(page, await bundleZip()); // within the autosave delay: the edit is still pending
  await expect(page.getByText(/so the import was stopped\. Nothing was changed\./)).toBeVisible();
  await expect(canvasLabels(page)).toHaveCount(2);
  expect(state.writes.some((write) => write.path === '/api/pipeline/graph')).toBe(false);
  expect(store.writes.map((write) => write.status)).toContain(500);
  fail = false;
});

test('a Project JSON of another installation is saved without its missing files, and Undo is saved', async ({ page }) => {
  const fixture = new URL('../../backend/tests/fixtures/project-json/from-other-installation.json', import.meta.url);
  const versionStatuses: number[] = [];
  const state = await installStandinApi(page, {
    graph: before(),
    extra: async (route, path, method) => {
      if (path === '/api/pipeline/file-check' && method === 'POST') {
        // None of the files is in this installation.
        const nodes: StandinNode[] = route.request().postDataJSON().graph.nodes;
        const missing = nodes.flatMap((node) => ((node.data.files as { filename: string }[] | undefined) ?? [])
          .map((file) => ({ node_id: node.id, label: node.data.label, filename: file.filename })));
        await route.fulfill({ json: { missing } });
        return true;
      }
      if (path === '/api/pipeline/versions/active' && method === 'POST') {
        // As the backend: a version cannot be saved with a file that is not in the storage.
        const nodes: StandinNode[] = route.request().postDataJSON().graph?.nodes ?? [];
        const status = nodes.some((node) => Array.isArray(node.data.files) && node.data.files.length > 0) ? 500 : 200;
        versionStatuses.push(status);
        await route.fulfill({ status, json: status === 200 ? { version: { uid: 'main', name: 'Main' } } : { error: 'Internal server error' } });
        return true;
      }
      return false;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasLabels(page)).toHaveCount(2);
  await importFile(page, { name: 'from-other-installation.json', mimeType: 'application/json', buffer: await readFile(fixture) });
  await expect(page.getByText(/These files are not in this installation and were left out: Orders CSV \(orders\.csv\); Count customers \(main\.py\)\./)).toBeVisible();
  await expect(canvasLabels(page)).toHaveCount(3);
  await expect.poll(() => versionStatuses.length, { timeout: 5000 }).toBeGreaterThan(0);
  expect(versionStatuses).not.toContain(500);
  await expect(page.getByText("Couldn't save", { exact: true })).toHaveCount(0);
  await undoAndExpectEarlierCanvas(page, state);
});
