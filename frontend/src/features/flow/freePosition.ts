export type XY = { x: number; y: number };

// Space that one step takes on the canvas, in flow units. Steps are about
// 220 x 90; the margin keeps a new step from touching its neighbours.
export const STEP_FOOTPRINT = { width: 260, height: 130 } as const;

const overlaps = (a: XY, b: XY) =>
  Math.abs(a.x - b.x) < STEP_FOOTPRINT.width && Math.abs(a.y - b.y) < STEP_FOOTPRINT.height;

/**
 * Return the first position near `start` where a new step does not overlap an
 * existing one. Candidates are tried row by row, to the right and then below,
 * so that repeated additions form a readable grid instead of a stack.
 */
export function findFreeNodePosition(start: XY, occupied: XY[], columns = 4, rows = 50): XY {
  for (let row = 0; row < rows; row++) {
    for (let column = 0; column < columns; column++) {
      const candidate = {
        x: Math.round(start.x + column * STEP_FOOTPRINT.width),
        y: Math.round(start.y + row * STEP_FOOTPRINT.height),
      };
      if (!occupied.some((position) => overlaps(position, candidate))) return candidate;
    }
  }
  return { x: Math.round(start.x), y: Math.round(start.y + rows * STEP_FOOTPRINT.height) };
}
