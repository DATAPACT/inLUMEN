import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/**
 * Known violations that need a design decision and are reported to the owner
 * instead of fixed here. Each entry matches one rule and one failure text, so
 * any other violation of the same rule still fails the test.
 */
const KNOWN_VIOLATIONS: { id: string; summary: RegExp; reason: string }[] = [
  {
    id: 'color-contrast',
    summary: /foreground color: #ffffff, background color: #8a75f0/,
    reason: 'Dark theme primary colour (--primary 250 80% 70%) with white text: 3.56:1, needs 4.5:1.',
  },
  {
    id: 'color-contrast',
    summary: /foreground color: #f8fcfb, background color: #209268/,
    reason: 'Light theme primary colour (--primary 158 64% 35%) with --primary-foreground: 3.77:1, needs 4.5:1.',
  },
];

const isKnown = (id: string, summary = '') =>
  KNOWN_VIOLATIONS.some((known) => known.id === id && known.summary.test(summary));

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
      nodes: nodes
        .filter(({ failureSummary }) => !isKnown(id, failureSummary))
        .map(({ target, failureSummary }) => ({ target, failureSummary })),
    }))
    .filter(({ nodes }) => nodes.length > 0);
  expect(serious).toEqual([]);
}
