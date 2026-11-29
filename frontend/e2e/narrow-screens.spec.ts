import { test, expect, type Locator } from '@playwright/test';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, step } from './helpers/standin';

/** The control is on screen and the topmost element at its centre belongs to it. */
async function expectReachable(control: Locator) {
  await expect(control).toBeVisible();
  // Allow for sub-pixel rounding at the panel edges.
  await expect(control).toBeInViewport({ ratio: 0.99 });
  const covered = await control.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    return top && (element === top || element.contains(top)) ? '' : (top?.outerHTML.slice(0, 160) ?? 'nothing');
  });
  expect(covered, 'element on top of the control').toBe('');
}

for (const width of [1024, 768]) {
  test(`the main controls are reachable and not covered at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await installStandinApi(page, { graph: { nodes: [step('1', 'source', 'Input'), step('2', 'task', 'Clean', 420, 120)], edges: [] } });
    await installConversationFixture(page);
    await page.goto('/');

    const library = page.getByRole('button', { name: 'Library', exact: true });
    const chat = page.getByRole('button', { name: 'Chat', exact: true });
    const help = page.getByRole('button', { name: 'Help', exact: true });
    for (const control of [library, chat, help]) await expectReachable(control);
    const canvas = page.locator('#canvas-panel .react-flow__pane');
    await expectReachable(page.locator('#canvas-panel .react-flow__node').first());
    expect((await canvas.boundingBox())!.width).toBeGreaterThan(width * 0.3);

    // With the library open, the Run tab is reachable and the canvas keeps room.
    if (await library.getAttribute('aria-pressed') !== 'true') await library.click();
    const runTab = page.getByRole('tab', { name: 'Run', exact: true });
    await expectReachable(runTab);
    await runTab.click();
    await expect(page.getByRole('heading', { name: 'Run pipeline' })).toBeVisible();
    await expectReachable(page.locator('#canvas-panel .react-flow__node').first());

    // With the chat open as well, its input and Send button are reachable.
    await chat.click();
    const input = page.getByPlaceholder('Describe the pipeline...');
    await expectReachable(input);
    // A disabled button takes no pointer events, so type first to enable Send.
    await input.fill('Add a step that removes empty rows');
    await expectReachable(page.getByRole('button', { name: 'Send', exact: true }));
    for (const control of [library, chat, help, runTab]) await expectReachable(control);
    expect((await canvas.boundingBox())!.width).toBeGreaterThan(150);
    await page.screenshot({ path: `test-results/narrow-${width}.png` });
  });
}
