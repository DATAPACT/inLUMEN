// Hands-on part of the guided tour.
//
// In three steps the tour shows, on the real canvas, how a small pipeline is
// built: Source, Task and Destination are dragged from the library and
// dropped on the canvas, moved and connected, and one is deleted with the
// right-click menu. A large pointer drawn by the tour shows each gesture. In
// the next step the user does the same.
//
// All of it happens on a practice canvas (see features/flow/practiceCanvas.ts):
// the user's pipeline is put aside while these steps are shown, nothing is
// saved, and the pipeline comes back when the tour moves on or closes.

import type { LibraryNodeInput } from '@/components/flow/FlowCanvas';

export type Point = { x: number; y: number };

/** What the tour needs from the page to use the practice canvas. */
export type PracticeCanvas = {
  /** Puts the user's pipeline aside, opens the component library and shows an empty canvas. */
  begin: () => Promise<void>;
  /** Puts the user's pipeline back. */
  end: () => void;
  clear: () => void;
  addFromLibrary: (item: LibraryNodeInput, point: Point) => string | null;
  moveStep: (id: string, point: Point) => void;
  connect: (sourceId: string, targetId: string) => Promise<boolean>;
  count: () => { nodes: number; edges: number };
};

export type PracticeKind = 'watch-add' | 'watch-connect' | 'watch-delete' | 'try' | 'watch-inspector';

/** Library items of the example, in pipeline order. */
export const EXAMPLE_ITEMS = ['core.source', 'core.task', 'core.destination'] as const;

/** What the tour draws over the page during an example. */
export type PointerState = {
  x: number;
  y: number;
  pressed: boolean;
  /** Label of the library item carried by the pointer. */
  carrying: string | null;
  /** Short word shown next to the pointer, such as "Right-click". */
  hint: string | null;
  /** Start of the connection being drawn; it ends at the pointer. */
  lineFrom: Point | null;
};

/** What moving the tour's pointer needs. */
export type PointerContext = {
  signal: AbortSignal;
  /** Current pointer, or null when it is not shown yet. */
  pointer: () => PointerState | null;
  setPointer: (next: PointerState | null) => void;
  /** Durations are multiplied by this; 0 in tests. */
  speed: number;
};

export type DemoContext = {
  signal: AbortSignal;
  canvas: PracticeCanvas;
  /** Current pointer, or null when it is not shown yet. */
  pointer: () => PointerState | null;
  setPointer: (next: PointerState | null) => void;
  /** Durations are multiplied by this; 0 in tests. */
  speed: number;
};

export class DemoAborted extends Error {
  constructor() { super('The example was stopped.'); this.name = 'DemoAborted'; }
}

const check = (signal: AbortSignal) => {
  if (signal.aborted) throw new DemoAborted();
};

export function wait(ctx: Pick<DemoContext, 'signal' | 'speed'>, ms: number): Promise<void> {
  check(ctx.signal);
  const duration = ms * ctx.speed;
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      ctx.signal.removeEventListener('abort', onAbort);
      resolve();
    }, duration);
    const onAbort = () => { window.clearTimeout(timer); reject(new DemoAborted()); };
    ctx.signal.addEventListener('abort', onAbort, { once: true });
  });
}

/** Waits until `find` returns something, for up to `ms`. */
export async function waitFor<T>(ctx: Pick<DemoContext, 'signal'>, find: () => T | null | undefined, ms = 4000): Promise<T | null> {
  const end = Date.now() + ms;
  for (;;) {
    check(ctx.signal);
    const found = find();
    if (found) return found;
    if (Date.now() >= end) return null;
    await wait({ signal: ctx.signal, speed: 1 }, 100);
  }
}

const ease = (t: number) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2);

/** Moves the pointer to `to` in `ms`, calling `onFrame` with each position. */
export async function movePointer(ctx: PointerContext, to: Point, ms: number, onFrame?: (point: Point) => void): Promise<void> {
  check(ctx.signal);
  const start = ctx.pointer() ?? { x: to.x, y: to.y, pressed: false, carrying: null, hint: null, lineFrom: null };
  const duration = ms * ctx.speed;
  if (duration <= 0) {
    ctx.setPointer({ ...start, x: to.x, y: to.y });
    onFrame?.(to);
    return;
  }
  const began = performance.now();
  await new Promise<void>((resolve, reject) => {
    const frame = (now: number) => {
      if (ctx.signal.aborted) { reject(new DemoAborted()); return; }
      const t = Math.min(1, (now - began) / duration);
      const point = { x: start.x + (to.x - start.x) * ease(t), y: start.y + (to.y - start.y) * ease(t) };
      ctx.setPointer({ ...(ctx.pointer() ?? start), ...point });
      onFrame?.(point);
      if (t < 1) requestAnimationFrame(frame);
      else resolve();
    };
    requestAnimationFrame(frame);
  });
}

export const patchPointer = (ctx: PointerContext, patch: Partial<PointerState>) => {
  const current = ctx.pointer();
  if (current) ctx.setPointer({ ...current, ...patch });
};

// --- Elements of the page ---------------------------------------------------

export const center = (element: Element): Point => {
  const rect = element.getBoundingClientRect();
  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
};

export const libraryItem = (id: string) => document.querySelector<HTMLElement>(`[data-tour-item="${id}"]`);
const canvasElement = () => document.querySelector<HTMLElement>('[data-tour="canvas"]');
const stepElement = (id: string) =>
  document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`);
const portOf = (id: string, kind: 'source' | 'target') =>
  stepElement(id)?.querySelector<HTMLElement>(`.react-flow__handle.${kind}`) ?? null;

/**
 * What a library item puts in a drag: the same data a real drag carries. The
 * item's own dragstart handler fills it in.
 */
export function libraryItemData(item: HTMLElement): LibraryNodeInput | null {
  try {
    const transfer = new DataTransfer();
    item.dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    const raw = transfer.getData('application/reactflow');
    return raw ? JSON.parse(raw) as LibraryNodeInput : null;
  } catch {
    return null;
  }
}

const itemLabel = (item: HTMLElement) => item.querySelector('h4')?.textContent?.trim() || item.textContent?.trim() || 'Step';

/** Where the example puts its steps, in a row: top left corners, in window coordinates. */
function slots(count = 3): Point[] | null {
  const canvas = canvasElement();
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  const top = rect.top + rect.height * 0.3;
  const shares = count === 3 ? [0.06, 0.38, 0.7] : Array.from({ length: count }, (_, index) => 0.03 + (0.66 * index) / Math.max(1, count - 1));
  return shares.map((share) => ({ x: rect.left + rect.width * share, y: top }));
}

async function exampleItems(ctx: Pick<DemoContext, 'signal'>, ids: readonly string[] = EXAMPLE_ITEMS) {
  const items: { element: HTMLElement; data: LibraryNodeInput }[] = [];
  for (const id of ids) {
    const element = await waitFor(ctx, () => libraryItem(id));
    const data = element ? libraryItemData(element) : null;
    if (!element || !data) return null;
    items.push({ element, data });
  }
  return items;
}

/** Puts the steps of `ids` (library items) on the canvas at once, optionally connected in a row. */
export async function placeExample(ctx: DemoContext, connected: boolean, ids: readonly string[] = EXAMPLE_ITEMS): Promise<string[] | null> {
  const items = await exampleItems(ctx, ids);
  const points = slots(ids.length);
  if (!items || !points) return null;
  ctx.canvas.clear();
  await wait(ctx, 50);
  const added = items.map((item, index) => ctx.canvas.addFromLibrary(item.data, points[index]));
  if (added.some((id) => !id)) return null;
  const steps = added as string[];
  // The new steps must be drawn before they can be connected or pointed at.
  await waitFor(ctx, () => steps.every(stepElement));
  if (connected) {
    for (let index = 1; index < steps.length; index += 1) {
      if (index > 1) await wait(ctx, 30);
      await ctx.canvas.connect(steps[index - 1], steps[index]);
    }
  }
  await wait(ctx, 300);
  return steps;
}

const startPointer = (ctx: DemoContext) => {
  if (ctx.pointer()) return;
  const canvas = canvasElement();
  const at = canvas ? center(canvas) : { x: window.innerWidth / 2, y: window.innerHeight / 2 };
  ctx.setPointer({ ...at, pressed: false, carrying: null, hint: null, lineFrom: null });
};

// --- The examples -------------------------------------------------------------

/** Drags Source, Task and Destination from the library onto the canvas. */
async function watchAdd(ctx: DemoContext): Promise<boolean> {
  const items = await exampleItems(ctx);
  const points = slots();
  if (!items || !points) return false;
  ctx.canvas.clear();
  startPointer(ctx);
  for (const [index, item] of items.entries()) {
    item.element.scrollIntoView({ block: 'nearest' });
    await movePointer(ctx, center(item.element), 700);
    patchPointer(ctx, { pressed: true });
    await wait(ctx, 250);
    patchPointer(ctx, { carrying: itemLabel(item.element) });
    await movePointer(ctx, points[index], 1100);
    ctx.canvas.addFromLibrary(item.data, points[index]);
    patchPointer(ctx, { pressed: false, carrying: null });
    await wait(ctx, 600);
  }
  return true;
}

async function dragConnection(ctx: DemoContext, sourceId: string, targetId: string) {
  const from = portOf(sourceId, 'source');
  const to = portOf(targetId, 'target');
  if (!from || !to) return;
  await movePointer(ctx, center(from), 700);
  patchPointer(ctx, { pressed: true, lineFrom: center(from) });
  await wait(ctx, 250);
  await movePointer(ctx, center(to), 1000);
  await ctx.canvas.connect(sourceId, targetId);
  patchPointer(ctx, { pressed: false, lineFrom: null });
  await wait(ctx, 500);
}

/** Moves the Task step, then connects Source to Task and Task to Destination. */
async function watchConnect(ctx: DemoContext): Promise<boolean> {
  const steps = await placeExample(ctx, false);
  if (!steps) return false;
  startPointer(ctx);
  const task = stepElement(steps[1]);
  if (task) {
    const grab = center(task);
    const corner = task.getBoundingClientRect();
    // Where the pointer holds the step, from its top left corner.
    const offset = { x: grab.x - corner.left, y: grab.y - corner.top };
    await movePointer(ctx, grab, 700);
    patchPointer(ctx, { pressed: true });
    await wait(ctx, 250);
    await movePointer(ctx, { x: grab.x, y: grab.y + 90 }, 1000, (point) => {
      ctx.canvas.moveStep(steps[1], { x: point.x - offset.x, y: point.y - offset.y });
    });
    patchPointer(ctx, { pressed: false });
    await wait(ctx, 500);
  }
  await dragConnection(ctx, steps[0], steps[1]);
  await dragConnection(ctx, steps[1], steps[2]);
  return true;
}

/** Deletes the Task step with the right-click menu; its connections go with it. */
async function watchDelete(ctx: DemoContext): Promise<boolean> {
  try {
    return await deleteWithMenu(ctx);
  } finally {
    // Stopped while the menu was open (Next, Replay or closing the tour): close it.
    closeOpenMenu();
  }
}

function closeOpenMenu() {
  const menu = document.querySelector<HTMLElement>('[role="menu"]');
  menu?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
}

async function deleteWithMenu(ctx: DemoContext): Promise<boolean> {
  const steps = await placeExample(ctx, true);
  if (!steps) return false;
  startPointer(ctx);
  const task = stepElement(steps[1]);
  if (!task) return false;
  const at = center(task);
  await movePointer(ctx, at, 800);
  patchPointer(ctx, { pressed: true, hint: 'Right-click' });
  await wait(ctx, 300);
  task.dispatchEvent(new MouseEvent('contextmenu', {
    bubbles: true, cancelable: true, clientX: at.x, clientY: at.y, button: 2, buttons: 2,
  }));
  patchPointer(ctx, { pressed: false });
  const item = await waitFor(ctx, () => Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
    .find((element) => /delete/i.test(element.textContent ?? '')), 2000);
  if (!item) return false;
  await wait(ctx, 500);
  patchPointer(ctx, { hint: null });
  await movePointer(ctx, center(item), 700);
  patchPointer(ctx, { pressed: true });
  await wait(ctx, 250);
  item.click();
  patchPointer(ctx, { pressed: false });
  await wait(ctx, 600);
  return true;
}

export const DEMOS: Record<Exclude<PracticeKind, 'try' | 'watch-inspector'>, (ctx: DemoContext) => Promise<boolean>> = {
  'watch-add': watchAdd,
  'watch-connect': watchConnect,
  'watch-delete': watchDelete,
};

// --- The user's turn -----------------------------------------------------------

export type TryProgress = { added: boolean; connected: boolean; deleted: boolean };
export const NO_PROGRESS: TryProgress = { added: false, connected: false, deleted: false };

/** Marks what the user did between two counts of the practice canvas. */
export function nextProgress(
  progress: TryProgress,
  before: { nodes: number; edges: number },
  after: { nodes: number; edges: number },
): TryProgress {
  return {
    added: progress.added || after.nodes > before.nodes,
    connected: progress.connected || after.edges > before.edges,
    deleted: progress.deleted || after.nodes < before.nodes,
  };
}
