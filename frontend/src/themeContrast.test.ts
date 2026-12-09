import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// Reads the colour tokens of both themes from index.css and checks the WCAG 2
// contrast of the pairings the interface uses for text, so that a later colour
// change cannot bring one below the limit unnoticed.

const css = readFileSync(resolve(__dirname, "index.css"), "utf8");

/** Tokens ("--name: H S% L%;") of the first block that starts with `selector {`. */
const tokensOf = (selector: string): Record<string, [number, number, number]> => {
  const start = css.indexOf(`${selector} {`);
  expect(start).toBeGreaterThanOrEqual(0);
  const block = css.slice(start, css.indexOf("}", start));
  const tokens: Record<string, [number, number, number]> = {};
  for (const match of block.matchAll(/--([a-z-]+):\s*([\d.]+)\s+([\d.]+)%\s+([\d.]+)%;/g)) {
    tokens[match[1]] = [Number(match[2]), Number(match[3]), Number(match[4])];
  }
  return tokens;
};

const hslToRgb = ([h, s, l]: [number, number, number]) => {
  const sat = s / 100;
  const light = l / 100;
  const k = (n: number) => (n + h / 30) % 12;
  const a = sat * Math.min(light, 1 - light);
  const f = (n: number) => light - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
  return [f(0), f(8), f(4)].map((value) => Math.round(value * 255));
};

const luminance = (rgb: number[]) => rgb
  .map((value) => value / 255)
  .map((value) => (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4))
  .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);

const contrast = (a: [number, number, number], b: [number, number, number]) => {
  const [high, low] = [luminance(hslToRgb(a)), luminance(hslToRgb(b))].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
};

/** [text token, background token]: text that must reach 4.5:1 (WCAG 2 AA, normal text). */
const TEXT_PAIRINGS: Array<[string, string]> = [
  ["primary-foreground", "primary"],
  ["accent-foreground", "accent"],
  ...["background", "card", "popover", "muted", "secondary"].map((surface): [string, string] => ["primary-text", surface]),
  ["foreground", "background"],
  ["card-foreground", "card"],
  ["popover-foreground", "popover"],
  ["secondary-foreground", "secondary"],
  ["muted-foreground", "background"],
  ["muted-foreground", "card"],
  // Text on pipeline nodes, including the 11px port labels.
  ...["node-fg", "node-muted", "node-subtle"].map((text): [string, string] => [text, "node-bg"]),
  ...["source", "task", "destination", "flow", "subpipeline"].map((type): [string, string] => [`type-${type}-text`, "node-bg"]),
];

const themes = { dark: tokensOf(":root"), light: tokensOf(".light") };

describe.each(Object.entries(themes))("%s theme colour tokens", (_name, own) => {
  // The light theme block sets only the tokens it changes; others come from :root.
  const tokens = { ...themes.dark, ...own };

  it.each(TEXT_PAIRINGS)("%s on %s reaches 4.5:1", (text, background) => {
    expect(tokens[text], `--${text}`).toBeDefined();
    expect(tokens[background], `--${background}`).toBeDefined();
    expect(contrast(tokens[text], tokens[background])).toBeGreaterThanOrEqual(4.5);
  });
});

describe("contrast helper", () => {
  it("gives 21:1 for white on black and matches a known pair", () => {
    expect(contrast([0, 0, 100], [0, 0, 0])).toBeCloseTo(21, 5);
    // #ffffff on #8a75f0 (the old dark primary, 250 80% 70%) measured 3.57:1 in the browser.
    expect(contrast([0, 0, 100], [250, 80, 70])).toBeCloseTo(3.57, 2);
  });
});
