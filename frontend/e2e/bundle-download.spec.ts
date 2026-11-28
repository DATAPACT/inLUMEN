import { test, expect, type Page } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import JSZip from 'jszip';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, openLibraryTab, step } from './helpers/standin';

const graph = {
  nodes: [step('1', 'source', 'Input', 100, 120), step('2', 'task', 'Clean', 400, 120), step('3', 'destination', 'Output', 700, 120)],
  edges: [
    { id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'input' },
    { id: 'e2', source: '2', target: '3', sourceHandle: 'output', targetHandle: 'data' },
  ],
};

// The bundle files the stand-in returns for each target.
const bundleFiles = (target: 'dagster' | 'argo') => [
  { path: 'README.md', filename: 'README.md', content: `# ${target} bundle\n` },
  { path: 'bundle-manifest.json', filename: 'bundle-manifest.json', content: JSON.stringify({ schema_version: 'inlumen.deployment-bundle@1', target }) },
  { path: 'nodes/2-clean/main.py', filename: 'main.py', flow_id: '2', content: 'print("clean")\n' },
  { path: 'nodes/2-clean/Dockerfile.2', filename: 'Dockerfile.2', role: 'dockerfile', content: 'FROM python:3.12-slim\n' },
  target === 'argo'
    ? { path: 'argo/workflow.yaml', filename: 'workflow.yaml', content: 'apiVersion: argoproj.io/v1alpha1\nkind: Workflow\n' }
    : { path: 'dagster/definitions.py', filename: 'definitions.py', content: 'from dagster import Definitions\n' },
];

async function installBundleApi(page: Page, requests: Record<string, unknown>[]) {
  await installStandinApi(page, { graph });
  await page.route('**/agentic_generate_dockerfiles', (route) => route.fulfill({ json: {
    dockerfiles: [{ dockerfile_filename: 'Dockerfile.2', content: 'FROM python:3.12-slim\n' }],
  } }));
  await page.route('**/agentic_generate_deployment_bundle', async (route) => {
    const body = route.request().postDataJSON();
    requests.push(body);
    const target = body.targets.argo ? 'argo' : 'dagster';
    await route.fulfill({ json: { files: bundleFiles(target), validation_report: { ok: true, errors: [] } } });
  });
  await installConversationFixture(page);
}

async function downloadedZip(page: Page, linkName: string) {
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: linkName }).click();
  const file = await download;
  const path = await file.path();
  return { name: file.suggestedFilename(), zip: await JSZip.loadAsync(await readFile(path)) };
}

test('the Dagster bundle downloads as a ZIP with the files of the bundle', async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  await installBundleApi(page, requests);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await page.getByRole('button', { name: 'Build Dagster bundle' }).click();
  await expect(page.getByText('Validation passed', { exact: true })).toBeVisible();
  expect(requests[0]).toMatchObject({ targets: { dagster: true, argo: false } });
  const { name, zip } = await downloadedZip(page, 'Download Dagster bundle');
  expect(name).toMatch(/^inlumen-dagster-bundle-\d+\.zip$/);
  expect(Object.keys(zip.files).filter((path) => !zip.files[path].dir).sort()).toEqual([
    'README.md', 'bundle-manifest.json', 'dagster/definitions.py', 'nodes/2-clean/Dockerfile.2', 'nodes/2-clean/main.py',
  ]);
  expect(await zip.file('nodes/2-clean/main.py')!.async('string')).toBe('print("clean")\n');
});

test('the Argo bundle downloads as a ZIP with its workflow', async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  await installBundleApi(page, requests);
  await page.goto('/');
  await openLibraryTab(page, 'Run');
  await page.getByRole('button', { name: 'Export Argo bundle' }).click();
  await expect(page.getByText('Validation passed', { exact: true })).toBeVisible();
  expect(requests[0]).toMatchObject({ targets: { dagster: false, argo: true } });
  const { name, zip } = await downloadedZip(page, 'Download Argo bundle');
  expect(name).toMatch(/^inlumen-argo-bundle-\d+\.zip$/);
  expect(await zip.file('argo/workflow.yaml')!.async('string')).toContain('kind: Workflow');
  expect(zip.file('README.md')).not.toBeNull();
});
