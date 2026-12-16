/**
 * Guided tour overlay: dims the page, frames the element of each step and shows a pop-up.
 * Rendered in a portal on document.body. Does not decide when the tour opens or
 * store whether it was seen; the parent controls `open` and handles `onClose`.
 */
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Button } from '@/components/ui/button';
import { Check, RotateCcw } from 'lucide-react';
import { cn } from '@/lib/utils';
import { TOUR_STEPS, TRY_TASKS, type TourStep } from '@/features/tutorial/tourSteps';
import { findTargetBox, placeInCorner, placePopover, type Box, type PopoverSide, type Size } from '@/features/tutorial/tourState';
import {
  DEMOS,
  DemoAborted,
  NO_PROGRESS,
  nextProgress,
  type PointerState,
  type PracticeCanvas,
  type TryProgress,
} from '@/features/tutorial/practice';
import { reveal, showStepTypes, watchInspector, type StepTypeShown } from '@/features/tutorial/reveal';
import { TourPointer } from './TourPointer';

type TutorialProps = {
  open: boolean;
  /** Called when the tour is finished or skipped. */
  onClose: (reason: 'finished' | 'skipped') => void;
  steps?: TourStep[];
  /**
   * The practice canvas of the page. Without it, steps with `practice` show
   * their text only.
   */
  practice?: PracticeCanvas;
  /** Multiplies the durations of the examples; 0 in tests. */
  demoSpeed?: number;
};

const HIGHLIGHT_PADDING = 4;
// Other pop-ups that manage focus themselves. Focus inside them is left alone.
const OTHER_LAYERS = '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"]';

const viewportSize = (): Size => ({ width: window.innerWidth, height: window.innerHeight });
const sameBox = (a: Box | null, b: Box | null) =>
  a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.width === b.width && a.height === b.height);

const pointerStyle = (side: PopoverSide, offset: number): React.CSSProperties => {
  const half = 6;
  const base: React.CSSProperties = { position: 'absolute', width: half * 2, height: half * 2, transform: 'rotate(45deg)' };
  // The pointer sits on the edge of the pop-up that faces the target.
  if (side === 'bottom') return { ...base, top: -half - 1, left: offset - half, borderRightWidth: 0, borderBottomWidth: 0 };
  if (side === 'top') return { ...base, bottom: -half - 1, left: offset - half, borderLeftWidth: 0, borderTopWidth: 0 };
  if (side === 'right') return { ...base, left: -half - 1, top: offset - half, borderRightWidth: 0, borderTopWidth: 0 };
  return { ...base, right: -half - 1, top: offset - half, borderLeftWidth: 0, borderBottomWidth: 0 };
};

/**
 * The tour: a dimmed page, a frame around the element of the current step,
 * and a pop-up with the text and Back, Next and Skip.
 * While open it re-measures the target every 300 ms and on resize/scroll, keeps
 * keyboard focus in the pop-up (Escape skips), and returns focus on close.
 */
export function Tutorial({ open, onClose, steps = TOUR_STEPS, practice, demoSpeed = 1 }: TutorialProps) {
  const [index, setIndex] = useState(0);
  const [target, setTarget] = useState<Box | null>(null);
  const [viewport, setViewport] = useState<Size>(viewportSize);
  const [popoverSize, setPopoverSize] = useState<Size>({ width: 0, height: 0 });
  const popoverRef = useRef<HTMLDivElement>(null);
  const nextRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const step = steps[Math.min(index, steps.length - 1)];
  const isLast = index >= steps.length - 1;
  const [pointer, setPointerState] = useState<PointerState | null>(null);
  const pointerRef = useRef<PointerState | null>(null);
  const setPointer = useCallback((next: PointerState | null) => {
    pointerRef.current = next;
    setPointerState(next);
  }, []);
  const [replay, setReplay] = useState(0);
  const [demoState, setDemoState] = useState<'idle' | 'playing' | 'done' | 'failed'>('idle');
  const [progress, setProgress] = useState<TryProgress>(NO_PROGRESS);
  const practiceKind = practice ? step?.practice : undefined;
  const interactive = practiceKind === 'try';
  const inPractice = open && !!practiceKind;
  const practiceReady = useRef<Promise<void> | null>(null);

  // The practice canvas is shown while a hands-on step is open, and the
  // user's pipeline is put back as soon as the tour leaves those steps or closes.
  useEffect(() => {
    if (!practice) return;
    if (inPractice) {
      practiceReady.current ??= practice.begin();
    } else if (practiceReady.current) {
      practiceReady.current = null;
      practice.end();
    }
  }, [inPractice, practice]);
  useEffect(() => () => {
    if (practiceReady.current) practice?.end();
    practiceReady.current = null;
  }, [practice]);

  // The panel a step opens, and the step types the Inspector step shows.
  const opens = step?.opens;
  const stepTypes = step?.stepTypes;
  const [typeShown, setTypeShown] = useState<StepTypeShown | null>(null);
  const [typesState, setTypesState] = useState<'playing' | 'done' | 'none'>('playing');

  // Plays the example of the step; a new step, Replay or closing stops it.
  useEffect(() => {
    if (!open || !practice || !practiceKind || practiceKind === 'try') return;
    const controller = new AbortController();
    const ctx = {
      signal: controller.signal,
      canvas: practice,
      pointer: () => pointerRef.current,
      setPointer,
      speed: demoSpeed,
    };
    setDemoState('playing');
    setTypeShown(null);
    void (async () => {
      try {
        await practiceReady.current;
        const shown = practiceKind === 'watch-inspector'
          ? await watchInspector({ ...ctx, opens: opens ?? [], stepTypes: stepTypes ?? [], onStepType: setTypeShown })
          : await DEMOS[practiceKind](ctx);
        if (!controller.signal.aborted) setDemoState(shown ? 'done' : 'failed');
      } catch (error) {
        if (!(error instanceof DemoAborted) && !controller.signal.aborted) setDemoState('failed');
      }
    })();
    return () => controller.abort();
  }, [demoSpeed, open, opens, practice, practiceKind, replay, setPointer, stepTypes]);

  // The pointer is only shown during an example.
  useEffect(() => {
    if (!practiceKind || practiceKind === 'try') setPointer(null);
  }, [practiceKind, setPointer]);

  // A step about a panel opens it first, clicking its button with the pointer.
  // The Inspector step then selects one step of each type in turn (on the
  // practice canvas, when there is one: the example above does it).
  useEffect(() => {
    if (!open || practiceKind || (!opens?.length && !stepTypes?.length)) return;
    const controller = new AbortController();
    const ctx = { signal: controller.signal, pointer: () => pointerRef.current, setPointer, speed: demoSpeed };
    setTypeShown(null);
    setTypesState('playing');
    void (async () => {
      try {
        if (opens?.length) await reveal(ctx, opens);
        if (stepTypes?.length) {
          const shown = await showStepTypes(ctx, stepTypes, setTypeShown);
          if (!controller.signal.aborted) setTypesState(shown > 0 ? 'done' : 'none');
        }
      } catch (error) {
        if (!(error instanceof DemoAborted)) console.warn('The tour could not open the panel:', error);
      } finally {
        if (!controller.signal.aborted) setPointer(null);
      }
    })();
    return () => {
      controller.abort();
      setPointer(null);
    };
  }, [demoSpeed, open, opens, practiceKind, replay, setPointer, stepTypes]);

  // Your turn: ticks a task when the practice canvas shows it was done.
  useEffect(() => {
    if (!open || !practice || !interactive) return;
    setProgress(NO_PROGRESS);
    let before = practice.count();
    const timer = window.setInterval(() => {
      const previous = before;
      const after = practice.count();
      before = after;
      setProgress(current => nextProgress(current, previous, after));
    }, 250);
    return () => window.clearInterval(timer);
  }, [interactive, open, practice]);

  // Start at the first step each time the tour opens, and give the focus
  // back to where it was when the tour closes.
  useLayoutEffect(() => {
    if (!open) return;
    setIndex(0);
    previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    return () => {
      // The Help window closes when the tour starts from it, so its button is
      // gone, or still inside the closing window: the focus then goes to the
      // Help button of the header.
      const previous = previousFocusRef.current;
      const usable = previous?.isConnected && !previous.closest('[data-state="closed"]');
      (usable ? previous : document.querySelector<HTMLElement>('[data-tour="help"]'))?.focus();
    };
  }, [open]);

  const measure = useCallback(() => {
    const size = viewportSize();
    setViewport(current => (current.width === size.width && current.height === size.height ? current : size));
    const box = step ? findTargetBox(step, size) : null;
    setTarget(current => (sameBox(current, box) ? current : box));
  }, [step]);

  // Follow the target: panels load late, and can be resized or closed.
  useLayoutEffect(() => {
    if (!open) return;
    measure();
    window.addEventListener('resize', measure);
    window.addEventListener('scroll', measure, true);
    const timer = window.setInterval(measure, 300);
    return () => {
      window.removeEventListener('resize', measure);
      window.removeEventListener('scroll', measure, true);
      window.clearInterval(timer);
    };
  }, [open, measure]);

  useLayoutEffect(() => {
    const element = popoverRef.current;
    if (!open || !element) return;
    const size = { width: element.offsetWidth, height: element.offsetHeight };
    setPopoverSize(current => (current.width === size.width && current.height === size.height ? current : size));
  }, [open, index, viewport, typeShown]);

  const skip = useCallback(() => onClose('skipped'), [onClose]);
  const next = useCallback(() => {
    if (isLast) onClose('finished');
    else setIndex(current => current + 1);
  }, [isLast, onClose]);
  const back = useCallback(() => setIndex(current => Math.max(0, current - 1)), []);

  useEffect(() => {
    if (open) nextRef.current?.focus();
  }, [open, index]);


  // Keyboard: Escape skips, Tab stays inside the pop-up.
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      const popover = popoverRef.current;
      if (!popover) return;
      if (event.key === 'Escape') {
        // Escape in an open menu (the right-click menu of the canvas) closes that menu.
        if (event.target instanceof Element && event.target.closest('[role="menu"]')) return;
        event.preventDefault();
        event.stopPropagation();
        skip();
        return;
      }
      if (event.key !== 'Tab' || interactive) return;
      const buttons = Array.from(popover.querySelectorAll<HTMLButtonElement>('button:not([disabled])'));
      if (buttons.length === 0) return;
      const position = buttons.indexOf(document.activeElement as HTMLButtonElement);
      const nextPosition = position === -1
        ? 0
        : (position + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length;
      event.preventDefault();
      buttons[nextPosition].focus();
    };
    const onFocusIn = (event: FocusEvent) => {
      const popover = popoverRef.current;
      const focused = event.target;
      if (!popover || !(focused instanceof Element) || popover.contains(focused)) return;
      if (focused.closest(OTHER_LAYERS)) return;
      // In "Your turn" the user works on the canvas and the library.
      if (interactive) return;
      nextRef.current?.focus();
    };
    document.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('focusin', onFocusIn);
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('focusin', onFocusIn);
    };
  }, [interactive, open, skip]);

  if (!open || !step) return null;

  const placement = step.corner && (practiceKind || step.stepTypes?.length)
    ? placeInCorner(popoverSize, viewport, 16, step.corner === 'left' ? 'left' : 'right')
    : placePopover(target, popoverSize, viewport);
  const dim = 'rgb(0 0 0 / 0.55)';

  return createPortal(
    <div data-tour-overlay="" style={{ position: 'fixed', inset: 0, zIndex: 100, pointerEvents: interactive && target ? 'none' : 'auto' }}>
      {interactive && target ? <ClickShield box={target} /> : null}
      {target ? (
        <div
          data-tour-highlight=""
          aria-hidden="true"
          className="rounded-lg ring-2 ring-ring transition-all duration-200 motion-reduce:transition-none"
          style={{
            position: 'fixed',
            left: target.left - HIGHLIGHT_PADDING,
            top: target.top - HIGHLIGHT_PADDING,
            width: target.width + HIGHLIGHT_PADDING * 2,
            height: target.height + HIGHLIGHT_PADDING * 2,
            // A very large shadow dims everything outside the frame.
            boxShadow: `0 0 0 9999px ${dim}`,
            pointerEvents: 'none',
          }}
        />
      ) : (
        <div aria-hidden="true" style={{ position: 'fixed', inset: 0, background: dim }} />
      )}
      <div
        ref={popoverRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="tour-title"
        aria-describedby="tour-text"
        className="w-80 max-w-[calc(100vw-1rem)] rounded-xl border border-border bg-popover p-4 text-popover-foreground shadow-2xl"
        style={{ position: 'fixed', left: placement.left, top: placement.top, pointerEvents: 'auto' }}
      >
        {placement.side ? (
          <div
            data-tour-pointer={placement.side}
            aria-hidden="true"
            className="border border-border bg-popover"
            style={pointerStyle(placement.side, placement.pointerOffset)}
          />
        ) : null}
        <h2 id="tour-title" className="text-sm font-semibold">{step.title}</h2>
        <p id="tour-text" className="mt-1.5 text-sm leading-relaxed text-muted-foreground">{step.text}</p>
        {practiceKind && practiceKind !== 'try' ? (
          <div className="mt-3 flex items-center gap-2 text-xs text-muted-foreground">
            <span aria-live="polite" className="mr-auto">
              {demoState === 'playing' ? 'Showing the example on the canvas…'
                : demoState === 'failed' ? 'The example could not be shown: the library items Source, Task and Destination were not found.'
                  : 'Example done.'}
            </span>
            <Button type="button" variant="outline" size="sm" className="h-7 gap-1 px-2 text-xs" onClick={() => setReplay(count => count + 1)}>
              <RotateCcw className="h-3 w-3" aria-hidden="true" />
              Replay
            </Button>
          </div>
        ) : null}
        {stepTypes?.length ? (
          <div className="mt-3 text-xs text-muted-foreground">
            <p aria-live="polite" data-tour-type-caption={typeShown?.type ?? ''} className="min-h-[3rem] rounded-md bg-muted/50 p-2 leading-relaxed text-foreground">
              {typeShown ? typeShown.caption
                : typesState === 'none' ? 'Add a step to the canvas to see its settings here.'
                  : 'Selecting a step on the canvas…'}
            </p>
            {/* With the practice canvas, the status and Replay of the example are shown above. */}
            {practiceKind ? null : (
              <div className="mt-2 flex items-center gap-2">
                <span className="mr-auto">{typesState === 'playing' ? 'Showing each type of step…' : typesState === 'done' ? 'Example done.' : ''}</span>
                <Button type="button" variant="outline" size="sm" className="h-7 gap-1 px-2 text-xs" onClick={() => setReplay(count => count + 1)}>
                  <RotateCcw className="h-3 w-3" aria-hidden="true" />
                  Replay
                </Button>
              </div>
            )}
          </div>
        ) : null}
        {practiceKind === 'try' ? (
          <ul className="mt-3 space-y-2 text-sm" aria-label="Tasks">
            {TRY_TASKS.map(task => {
              const done = progress[task.key];
              return (
                <li key={task.key} data-tour-task={task.key} data-done={done ? 'true' : 'false'} className="flex gap-2">
                  <span
                    className={cn(
                      'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                      done ? 'border-primary bg-primary text-primary-foreground' : 'border-muted-foreground/50',
                    )}
                  >
                    {done ? <Check className="h-3 w-3" aria-hidden="true" /> : null}
                  </span>
                  <span className={cn(done && 'text-muted-foreground line-through')}>
                    {task.text}
                    <span className="sr-only">{done ? ' Done.' : ' Not done yet.'}</span>
                  </span>
                </li>
              );
            })}
          </ul>
        ) : null}
        <div className="mt-4 flex items-center gap-2">
          <span className="mr-auto text-xs text-muted-foreground" aria-live="polite">
            Step {index + 1} of {steps.length}
          </span>
          <Button type="button" variant="ghost" size="sm" className="h-8 px-2 text-xs" onClick={skip}>
            Skip
          </Button>
          <Button type="button" variant="outline" size="sm" className="h-8 px-3 text-xs" onClick={back} disabled={index === 0}>
            Back
          </Button>
          <Button ref={nextRef} type="button" size="sm" className="h-8 px-3 text-xs" onClick={next}>
            {isLast ? 'Done' : 'Next'}
          </Button>
        </div>
      </div>
      {pointer && practiceKind !== 'try' ? <TourPointer pointer={pointer} /> : null}
    </div>,
    document.body,
  );
}

/** Blocks clicks around `box`, so only the framed part of the page can be used. */
function ClickShield({ box }: { box: Box }) {
  const right = box.left + box.width;
  const bottom = box.top + box.height;
  const parts: React.CSSProperties[] = [
    { left: 0, top: 0, right: 0, height: Math.max(0, box.top) },
    { left: 0, top: bottom, right: 0, bottom: 0 },
    { left: 0, top: box.top, width: Math.max(0, box.left), height: box.height },
    { left: right, top: box.top, right: 0, height: box.height },
  ];
  return (
    <>
      {parts.map((style, position) => (
        <div key={position} data-tour-shield="" aria-hidden="true" style={{ position: 'fixed', pointerEvents: 'auto', ...style }} />
      ))}
    </>
  );
}

/** The entry in the Help window that starts the tour again. */
export function TutorialHelpEntry({ onStart }: { onStart: () => void }) {
  return (
    <div className="rounded-xl border border-border bg-muted/35 p-3">
      <div className="mb-1 font-medium">Guided tour</div>
      <p>A short walk through the main parts of the workspace. It opens once on first use; start it again here.</p>
      <Button type="button" variant="outline" size="sm" className="mt-2" onClick={onStart}>
        Start the tour
      </Button>
    </div>
  );
}
