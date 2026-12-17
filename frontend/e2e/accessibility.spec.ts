import { test, expect, type Page } from '@playwright/test';
import JSZip from 'jszip';
import { expectNoSeriousA11yViolations } from './helpers/axe';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, openLibraryTab, step, testModel, type ExtraHandler } from './helpers/standin';

const graph = {
  nodes: [step('1', 'source', 'Input', 100, 120), step('2', 'task', 'Clean', 400, 120), step('3', 'destination', 'Output', 700, 120)],
  edges: [
    { id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'input' },
    { id: 'e2', source: '2', target: '3', sourceHandle: 'output', targetHandle: 'data' },
  ],
};

const OPEN_DIALOG = '[role="dialog"][data-state="open"]';

async function openEditor(page: Page, extra?: ExtraHandler) {
  await installStandinApi(page, { graph, models: [testModel], extra });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(page.locator('#canvas-panel .react-flow__node')).toHaveCount(3);
}

test('the editor in the light theme has no serious accessibility violations', async ({ page }) => {
  await openEditor(page);
  await page.getByTitle('Switch to light mode', { exact: true }).click();
  await expect(page.getByTitle('Switch to dark mode', { exact: true })).toBeVisible();
  await openLibraryTab(page, 'Lab');
  await expectNoSeriousA11yViolations(page);
  await openLibraryTab(page, 'Run');
  await expectNoSeriousA11yViolations(page);
});

test('the settings dialog has no serious accessibility violations', async ({ page }) => {
  await openEditor(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await expect(page.locator(OPEN_DIALOG)).toBeVisible();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
});

test('the plugin manager has no serious accessibility violations', async ({ page }) => {
  await openEditor(page, async (route, path) => {
    if (path !== '/api/plugins') return false;
    await route.fulfill({ json: { plugins: [], can_manage: true } });
    return true;
  });
  await openLibraryTab(page, 'Lab');
  await page.getByRole('button', { name: 'Manage', exact: true }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Plugins' });
  await expect(dialog).toBeVisible();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
  await dialog.getByRole('tab', { name: 'Add plugin' }).click();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
});

test('the import dialogs have no serious accessibility violations', async ({ page }) => {
  await openEditor(page, async (route, path) => {
    if (path !== '/api/pipeline/design-from-artifact') return false;
    const consent = (route.request().postData() || '').includes('name="consent"');
    await route.fulfill({ json: consent
      ? { kind: 'code-zip', project: graph, notes: ['Inferred by the model.'], step_count: 3, connection_count: 2, source_files: [] }
      : { kind: 'code-zip', needs_model: true, name: 'analysis.zip', total_chars: 100,
        files_to_send: [{ path: 'analysis/clean.py', part: 'whole file', chars: 100 }],
        files_not_sent: [{ path: 'analysis/model.bin', size_bytes: 2048 }] } });
    return true;
  });
  const code = new JSZip();
  code.file('analysis/clean.py', 'print(1)\n');
  await page.locator('input[type="file"][accept*=".zip"][accept*=".yaml"]').setInputFiles({
    name: 'analysis.zip', mimeType: 'application/zip', buffer: await code.generateAsync({ type: 'nodebuffer' }),
  });
  await expect(page.getByTestId('code-import-consent')).toBeVisible();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
  await page.getByRole('button', { name: 'Send and build design' }).click();
  await page.getByRole('region', { name: /Notifications/ }).getByRole('button', { name: 'Details', exact: true }).click();
  await expect(page.locator(OPEN_DIALOG)).toBeVisible();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
});

test('the graph change preview has no serious accessibility violations', async ({ page }) => {
  await openEditor(page);
  await page.route('**/simple_chat', (route) => route.fulfill({ json: {
    assistant_message: 'Renamed the task.',
    graph: { ...graph, nodes: graph.nodes.map((node) => node.id === '2' ? { ...node, data: { ...node.data, label: 'Clean and sort' } } : node) },
    sync: { status: 'preview', guardrail_passed: true, graph_safe_to_apply: true, preview_pending: true },
  } }));
  await page.getByRole('button', { name: 'Chat', exact: true }).click();
  await page.getByPlaceholder('Describe the pipeline...').fill('Rename the task');
  await page.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Review proposed graph' })).toBeVisible();
  await expectNoSeriousA11yViolations(page, OPEN_DIALOG);
});

test('each step of the tour has no serious accessibility violations', async ({ page }) => {
  await openEditor(page);
  await page.getByRole('button', { name: 'Help' }).click();
  await page.getByRole('button', { name: 'Start the tour' }).click();
  const steps = 11;
  for (let index = 1; index <= steps; index++) {
    const popup = page.getByRole('dialog').filter({ hasText: `Step ${index} of ${steps}` });
    await expect(popup).toBeVisible();
    await expectNoSeriousA11yViolations(page, '[role="dialog"]');
    // A click, so that the pointer rests on Next of the following step when two
    // steps share a target: the hover colour of the button is checked too.
    if (index < steps) await popup.getByRole('button', { name: 'Next' }).click();
  }
  // The steps of the pipeline are back after the practice canvas of the tour.
  await expect(page.locator('#canvas-panel .react-flow__node')).toHaveCount(3);
});
