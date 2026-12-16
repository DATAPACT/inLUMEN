import { test, expect } from '@playwright/test';
import { installConversationFixture } from './helpers/conversation';

const titles = [
  'Welcome to inLUMEN',
  'Component library',
  'Add a step',
  'Move and connect steps',
  'Delete a step',
  'Your turn',
  'Inspector',
  'Chat',
  'Save, import and export',
  'Code and Run',
  'Help',
];

test('the tour stays closed in browser tests and can be walked through from Help', async ({ page }) => {
  await page.route('**/api/**', route => route.fulfill({
    json: { nodes: [], edges: [], configs: [], runs: [], versions: [], definitions: [] },
    headers: { ETag: '"1"' },
  }));
  await installConversationFixture(page);
  // The hands-on steps use a practice canvas that must never be saved.
  const graphWrites: string[] = [];
  page.on('request', request => {
    if (request.method() !== 'GET' && /\/api\/(graph\/|pipeline\/(graph|versions))/.test(request.url())) {
      graphWrites.push(`${request.method()} ${request.url()}`);
    }
  });
  await page.goto('/');

  // A fresh profile under automation: the tour must not open by itself.
  const help = page.getByRole('button', { name: 'Help' });
  await expect(help).toBeVisible();
  await expect(page.locator('[data-tour-overlay]')).toHaveCount(0);

  await help.click();
  await page.getByRole('button', { name: 'Start the tour' }).click();

  for (const [index, title] of titles.entries()) {
    const popup = page.getByRole('dialog', { name: title });
    await expect(popup).toBeVisible();
    await expect(popup).toContainText(`Step ${index + 1} of ${titles.length}`);
    await expect(popup).toBeInViewport({ ratio: 1 });
    // A step about a panel opens it, so the panel is there to be seen.
    if (title === 'Component library') await expect(page.locator('[data-tour="library"]')).toBeVisible();
    if (title === 'Inspector') {
      await expect(page.locator('[data-tour="inspector"]')).toBeVisible();
      // One step of each type is put on the practice canvas and selected in turn.
      await expect(popup.locator('[data-tour-type-caption="source"]')).toBeVisible();
      await expect(page.locator('[data-tour="inspector"]')).toHaveAttribute('data-node-selected', 'true');
    }
    if (title === 'Chat') await expect(page.locator('[data-tour="chat"]')).toBeVisible();
    if (title === 'Code and Run') await expect(page.locator('[data-tour="run-tab"]')).toHaveAttribute('data-state', 'active');
    if (title === 'Help') {
      // The Help button is always on screen, so this step has a frame and a pointer.
      await expect(page.locator('[data-tour-highlight]')).toBeVisible();
      await expect(popup.locator('[data-tour-pointer]')).toBeVisible();
    }
    await popup.getByRole('button', { name: index === titles.length - 1 ? 'Done' : 'Next' }).click();
  }
  await expect(page.locator('[data-tour-overlay]')).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem('inlumen-tutorial-seen'))).not.toBeNull();
  expect(graphWrites).toEqual([]);

  // Escape skips the tour.
  await help.click();
  await page.getByRole('button', { name: 'Start the tour' }).click();
  await expect(page.getByRole('dialog', { name: titles[0] })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('[data-tour-overlay]')).toHaveCount(0);
});
