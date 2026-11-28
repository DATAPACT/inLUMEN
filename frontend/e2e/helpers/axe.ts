import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/**
 * The accessibility check of the editor tests: WCAG 2 A and AA rules, and a
 * test fails on a critical or serious violation. Same rule set as the first
 * check in editor.spec.ts. `include` limits the check to one part of the page,
 * for example an open dialog.
 */
export async function expectNoSeriousA11yViolations(page: Page, include?: string) {
  // Dialogs fade in; colours measured during the fade are not the real ones.
  await expect.poll(() => page.evaluate(() =>
    document.getAnimations().filter((animation) => animation.playState === 'running' && Number.isFinite(animation.effect?.getComputedTiming().endTime)).length,
  )).toBe(0);
  let builder = new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa']);
  if (include) builder = builder.include(include);
  const result = await builder.analyze();
  const serious = result.violations
    .filter((item) => ['critical', 'serious'].includes(item.impact || ''))
    .map(({ id, nodes }) => ({
      id,
      nodes: nodes.map(({ target, failureSummary }) => ({ target, failureSummary })),
    }));
  expect(serious).toEqual([]);
}
