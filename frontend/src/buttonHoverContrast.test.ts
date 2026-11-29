import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The hover colour of primary buttons (--primary-hover) with the button text
// (--primary-foreground) must reach 4.5:1 (WCAG 2 AA, normal text) in both
// themes. Same method as the token contrast test of the theme work (#255),
// which this check can join once both are merged.

const css = readFileSync(resolve(__dirname, "index.css"), "utf8");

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

const dark = tokensOf(":root");
const themes = { dark, light: { ...dark, ...tokensOf(".light") } };

describe.each(Object.entries(themes))("%s theme primary button hover", (_name, tokens) => {
  it("has its own hover token, used by the default button", () => {
    expect(tokens["primary-hover"]).toBeDefined();
    const button = readFileSync(resolve(__dirname, "components/ui/button.tsx"), "utf8");
    expect(button).toContain("hover:bg-primary-hover");
    expect(button).not.toContain("hover:bg-primary/90");
  });

  it("keeps the button text at 4.5:1 or more", () => {
    expect(contrast(tokens["primary-foreground"], tokens["primary-hover"])).toBeGreaterThanOrEqual(4.5);
  });
});
