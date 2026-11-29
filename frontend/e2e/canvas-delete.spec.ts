import { test, expect, type Page } from '@playwright/test';
import { expectNoSeriousA11yViolations } from './helpers/axe';
import { installConversationFixture } from './helpers/conversation';
import { installStandinApi, step, type ExtraHandler, type StandinGraph } from './helpers/standin';

const graph = {
  nodes: [step('1', 'source', 'Input', 100, 120), step('2', 'destination', 'Output', 500, 120)],
  edges: [{ id: 'e1', source: '1', target: '2', sourceHandle: 'data', targetHandle: 'data' }],
};

const canvasNodes = (page: Page) => page.locator('#canvas-panel .react-flow__node');
const menu = (page: Page) => page.getByRole('menu');

/** Fires a contextmenu event and returns whether the page cancelled it. */
const contextMenuCancelled = (page: Page, selector: string) => page.evaluate((target) => {
  const element = document.querySelector(target)!;
  const box = element.getBoundingClientRect();
  const event = new MouseEvent('contextmenu', {
    bubbles: true, cancelable: true, clientX: box.left + 5, clientY: box.top + 5,
  });
  element.dispatchEvent(event);
  return event.defaultPrevented;
}, selector);

async function openEditor(page: Page) {
  // The stand-in keeps added and deleted steps in its graph, so the canvas
  // polling reads back what the editor wrote.
  const current: StandinGraph = structuredClone(graph);
  const deleted: string[] = [];
  const extra: ExtraHandler = async (route, path, method) => {
    if (path === '/api/graph/nodes' && method === 'POST') {
      const { properties } = route.request().postDataJSON();
      current.nodes.push(step(String(properties.flow_id), properties.type, properties.label, properties.x, properties.y));
    } else if (path.startsWith('/api/graph/nodes/') && method === 'DELETE') {
      const id = decodeURIComponent(path.split('/').pop()!);
      deleted.push(id);
      current.nodes = current.nodes.filter((node) => node.id !== id);
      current.edges = current.edges.filter((edge) => edge.source !== id && edge.target !== id);
    } else {
      return false;
    }
    state.graph = current;
    state.revision++;
    await route.fulfill({ json: { ok: true }, headers: { ETag: `"${state.revision}"` } });
    return true;
  };
  const state = await installStandinApi(page, { graph: current, extra });
  await installConversationFixture(page);
  await page.goto('/');
  await expect(canvasNodes(page)).toHaveCount(2);
  return { state, deleted };
}

test('a step is deleted by right click, comes back with Undo, and is deleted with the Delete key', async ({ page }) => {
  const { deleted } = await openEditor(page);

  // Add a step from the library with the keyboard.
  await page.getByRole('button', { name: 'Library', exact: true }).click();
  await page.getByRole('button', { name: 'Add Task to the canvas', exact: true }).press('Enter');
  await expect(canvasNodes(page)).toHaveCount(3);
  const added = canvasNodes(page).filter({ hasText: 'Task' });
  await expect(added).toHaveCount(1);

  // Right click opens the menu; Delete removes the step.
  await added.click({ button: 'right' });
  await expect(menu(page)).toBeVisible();
  await expectNoSeriousA11yViolations(page, '[role="menu"]');
  await menu(page).getByRole('menuitem', { name: /Delete step/ }).click();
  await expect(menu(page)).toHaveCount(0);
  await expect(canvasNodes(page)).toHaveCount(2);
  await expect.poll(() => deleted).toEqual(['3']);

  // Undo brings the step back.
  await page.getByRole('button', { name: 'Undo graph change' }).click();
  await expect(canvasNodes(page)).toHaveCount(3);

  // Select the step and press Delete.
  const restored = canvasNodes(page).filter({ hasText: 'Task' });
  await restored.click();
  await restored.focus();
  await page.keyboard.press('Delete');
  await expect(canvasNodes(page)).toHaveCount(2);
  await expect.poll(() => deleted).toEqual(['3', '3']);
  await expect(page.getByLabel('Pipeline save status')).toHaveAttribute('data-save-state', 'saved');
});

test('a connection is deleted by right click', async ({ page }) => {
  await openEditor(page);
  const edges = page.locator('#canvas-panel .react-flow__edge');
  await expect(edges).toHaveCount(1);
  expect(await contextMenuCancelled(page, '#canvas-panel .react-flow__edge')).toBe(true);
  await expect(menu(page)).toBeVisible();
  await menu(page).getByRole('menuitem', { name: /Delete connection/ }).click();
  await expect(edges).toHaveCount(0);
  await expect(canvasNodes(page)).toHaveCount(2);
});

test('the menu opens from the keyboard, closes with Escape, and leaves the browser menu on the empty canvas', async ({ page }) => {
  const { deleted } = await openEditor(page);

  // The empty canvas keeps the browser's own menu.
  expect(await contextMenuCancelled(page, '#canvas-panel .react-flow__pane')).toBe(false);
  await expect(menu(page)).toHaveCount(0);

  const first = canvasNodes(page).first();
  await first.focus();
  await page.keyboard.press('Shift+F10');
  await expect(menu(page)).toBeVisible();
  await expect(menu(page).getByRole('menuitem', { name: /Delete step/ })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu(page)).toHaveCount(0);
  await expect(first).toBeFocused();
  await expect(canvasNodes(page)).toHaveCount(2);

  // In the light theme the open menu also passes the check.
  await page.getByTitle('Switch to light mode', { exact: true }).click();
  await expect(page.getByTitle('Switch to dark mode', { exact: true })).toBeVisible();
  await first.focus();
  await page.keyboard.press('Shift+F10');
  await expect(menu(page)).toBeVisible();
  await expectNoSeriousA11yViolations(page, '[role="menu"]');
  await page.keyboard.press('Escape');

  // Backspace and Delete in a text field never delete a step.
  await first.click();
  const field = page.locator('[data-tour="inspector"] input[type="text"], [data-tour="inspector"] input:not([type])').first();
  await field.click();
  await page.keyboard.press('End');
  await page.keyboard.press('Backspace');
  await page.keyboard.press('Delete');
  await expect(field).toBeFocused();
  await expect(canvasNodes(page)).toHaveCount(2);
  expect(deleted).toEqual([]);
});

test('Delete and Backspace in an open dialog do not remove the selected step behind it', async ({ page }) => {
  const { deleted } = await openEditor(page);
  await canvasNodes(page).first().click();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const dialog = page.locator('[role="dialog"][data-state="open"]');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button').first().focus();
  await page.keyboard.press('Delete');
  await page.keyboard.press('Backspace');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(canvasNodes(page)).toHaveCount(2);
  expect(deleted).toEqual([]);
});
