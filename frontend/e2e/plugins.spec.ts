import { test, expect } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, openLibraryTab } from './helpers/standin';

const manifestPath = new URL('./fixtures/word-counter.plugin.json', import.meta.url);

test('a plugin installed from a manifest file appears as a step in the library', async ({ page }) => {
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const installed: Record<string, unknown>[] = [];
  const posted: unknown[] = [];
  await installStandinApi(page, {
    extra: async (route, path, method) => {
      if (path === '/api/plugins' && method === 'GET') {
        await route.fulfill({ json: { plugins: installed, can_manage: true } });
        return true;
      }
      if (path === '/api/admin/plugins' && method === 'POST') {
        const body = route.request().postDataJSON();
        posted.push(body.manifest);
        const plugin = {
          id: body.manifest.id, version: body.manifest.version, name: body.manifest.name,
          description: body.manifest.description, publisher: body.manifest.publisher,
          step_type: body.manifest.step_type, template: `plugin:${body.manifest.id}`,
          source: 'admin', installed_at: '2026-11-28T10:00:00Z', manifest: body.manifest,
        };
        installed.push(plugin);
        await route.fulfill({ status: 201, json: plugin });
        return true;
      }
      return false;
    },
  });
  await installConversationFixture(page);
  await page.goto('/');
  await openLibraryTab(page, 'Lab');
  await expect(page.getByText('No plugins available.', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Manage', exact: true }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Plugins' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('tab', { name: 'Add plugin' }).click();
  const chooser = page.waitForEvent('filechooser');
  await dialog.getByRole('button', { name: 'Load file' }).click();
  await (await chooser).setFiles(fileURLToPath(manifestPath));
  await expect(dialog.getByRole('textbox', { name: 'Plugin definition JSON' })).toHaveValue(/test\.word-counter/);
  await dialog.getByRole('button', { name: 'Add plugin' }).click();
  await expect(page.getByText('Word Counter 1.2.0 added', { exact: true })).toBeVisible();
  expect(posted).toEqual([manifest]);
  // The dialog returns to the list of available plugins.
  await expect(dialog.getByRole('tab', { name: 'Available (1)' })).toHaveAttribute('data-state', 'active');
  await expect(dialog).toContainText('Word Counter');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  const library = page.locator('[data-tour="library"]');
  await expect(library.getByText('Plugins', { exact: false }).first()).toContainText('(1)');
  const item = library.locator('[draggable="true"]').filter({ hasText: 'Word Counter' });
  await expect(item).toBeVisible();
  await expect(item).toContainText('Task');
});
