// Opening the panel a step of the tour talks about.
//
// A step about a panel (Chat, Inspector, the Run tab…) is of little use when
// the panel is closed. Such a step lists the clicks that open it; before the
// text is read, the tour's pointer moves to each button and clicks it, so the
// user sees both the panel and how to open it. A click is left out when its
// panel is already on screen.

import { center, movePointer, patchPointer, placeExample, wait, waitFor, type DemoContext, type PointerContext } from './practice';

export type RevealClick = {
  /** The element to click. */
  click: string;
  /** Skip the click when this element is already on screen. */
  unless: string;
};

/** The first element matching `selector` that is on screen. */
const onScreen = (selector: string): HTMLElement | null => {
  for (const element of document.querySelectorAll<HTMLElement>(selector)) {
    const rect = element.getBoundingClientRect();
    if (rect.width > 1 && rect.height > 1
      && rect.right > 0 && rect.bottom > 0
      && rect.left < window.innerWidth && rect.top < window.innerHeight) return element;
  }
  return null;
};

/** A mouse or pointer event with the window as its `view`, or without one where that is refused (jsdom). */
function mouseEvent(type: string, init: MouseEventInit, pointer: boolean): MouseEvent {
  const make = (withView: MouseEventInit) => pointer && typeof PointerEvent === 'function'
    ? new PointerEvent(type, { ...withView, pointerType: 'mouse', isPrimary: true })
    : new MouseEvent(type, withView);
  try {
    return make({ ...init, view: window });
  } catch {
    return make(init);
  }
}

/** Clicks like a user does: Radix tabs switch on mouse down, buttons on click. */
function press(element: HTMLElement) {
  const at = center(element);
  // The canvas needs `view`: its drag handling reads the window from the event.
  const init = { bubbles: true, cancelable: true, clientX: at.x, clientY: at.y, button: 0 };
  element.dispatchEvent(mouseEvent('pointerdown', init, true));
  element.dispatchEvent(mouseEvent('mousedown', init, false));
  element.dispatchEvent(mouseEvent('pointerup', init, true));
  element.dispatchEvent(mouseEvent('mouseup', init, false));
  element.click();
}

/**
 * Makes the clicks of `clicks` that are needed, showing each with the pointer.
 * Returns true when the last panel is on screen at the end.
 */
export async function reveal(ctx: PointerContext, clicks: RevealClick[]): Promise<boolean> {
  for (const { click, unless } of clicks) {
    if (onScreen(unless)) continue;
    const button = await waitFor(ctx, () => onScreen(click), 2000);
    if (!button) return false;
    if (!ctx.pointer()) {
      // Start a little below the button, so the move to it is seen.
      const at = center(button);
      ctx.setPointer({ x: at.x, y: Math.min(window.innerHeight - 40, at.y + 220), pressed: false, carrying: null, hint: null, lineFrom: null });
    }
    await movePointer(ctx, center(button), 700);
    patchPointer(ctx, { pressed: true, hint: 'Click' });
    await wait(ctx, 250);
    press(button);
    patchPointer(ctx, { pressed: false });
    // The panel opens and may load late.
    await waitFor(ctx, () => onScreen(unless), 3000);
    await wait(ctx, 400);
    patchPointer(ctx, { hint: null });
  }
  const last = clicks[clicks.length - 1];
  return !last || !!onScreen(last.unless);
}

/** One step type shown in the Inspector, with what to look at there. */
export type StepTypeShown = { type: string; label: string; caption: string };

const stepOfType = (type: string) => {
  for (const node of document.querySelectorAll<HTMLElement>('.react-flow__node')) {
    if (node.querySelector(`[data-step-type="${CSS.escape(type)}"]`) && onScreen(`[data-id="${CSS.escape(node.dataset.id ?? '')}"].react-flow__node`)) return node;
  }
  return null;
};

/**
 * Selects one step of each type in `types` that is on the canvas, in turn,
 * so the Inspector shows the settings of each. `onShow` is called with the
 * type being shown. Returns how many types were shown.
 */
export async function showStepTypes(
  ctx: PointerContext,
  types: StepTypeShown[],
  onShow: (shown: StepTypeShown) => void,
): Promise<number> {
  let shown = 0;
  for (const item of types) {
    const node = stepOfType(item.type);
    if (!node) continue;
    if (!ctx.pointer()) {
      const at = center(node);
      ctx.setPointer({ x: at.x, y: Math.min(window.innerHeight - 40, at.y + 160), pressed: false, carrying: null, hint: null, lineFrom: null });
    }
    patchPointer(ctx, { hint: item.label });
    await movePointer(ctx, center(node), 700);
    patchPointer(ctx, { pressed: true });
    await wait(ctx, 250);
    press(node);
    patchPointer(ctx, { pressed: false });
    onShow(item);
    shown += 1;
    await wait(ctx, 2600);
  }
  return shown;
}

/** Library items of the Inspector example: one step of each type the library offers. */
export const INSPECTOR_EXAMPLE_ITEMS = ['core.source', 'core.task', 'core.flow', 'core.destination'] as const;

export type InspectorDemoContext = DemoContext & {
  opens: RevealClick[];
  stepTypes: StepTypeShown[];
  onStepType: (shown: StepTypeShown) => void;
};

/**
 * The Inspector example, on the practice canvas: opens the Inspector, puts
 * one step of each type on the canvas, then selects each in turn.
 */
export async function watchInspector(ctx: InspectorDemoContext): Promise<boolean> {
  // Open the Inspector first: the canvas gets narrower, and the steps are placed in what is left.
  await reveal(ctx, ctx.opens);
  const steps = await placeExample(ctx, true, INSPECTOR_EXAMPLE_ITEMS);
  if (!steps) return false;
  return (await showStepTypes(ctx, ctx.stepTypes, ctx.onStepType)) > 0;
}
