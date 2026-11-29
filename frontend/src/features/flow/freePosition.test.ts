import { describe, expect, it } from "vitest";
import { findFreeNodePosition, STEP_FOOTPRINT } from "./freePosition";

describe("findFreeNodePosition", () => {
  it("uses the start position on an empty canvas", () => {
    expect(findFreeNodePosition({ x: 100.4, y: 50.6 }, [])).toEqual({ x: 100, y: 51 });
  });

  it("moves to the right of an occupied start position", () => {
    expect(findFreeNodePosition({ x: 0, y: 0 }, [{ x: -10, y: 10 }])).toEqual({ x: STEP_FOOTPRINT.width, y: 0 });
  });

  it("starts a new row when the first row is full", () => {
    const occupied = [0, 1, 2, 3].map((column) => ({ x: column * STEP_FOOTPRINT.width, y: 0 }));
    expect(findFreeNodePosition({ x: 0, y: 0 }, occupied)).toEqual({ x: 0, y: STEP_FOOTPRINT.height });
  });

  it("gives distinct positions for repeated additions", () => {
    const occupied: { x: number; y: number }[] = [];
    for (let index = 0; index < 6; index++) occupied.push(findFreeNodePosition({ x: 0, y: 0 }, occupied));
    expect(new Set(occupied.map(({ x, y }) => `${x},${y}`)).size).toBe(6);
  });
});
