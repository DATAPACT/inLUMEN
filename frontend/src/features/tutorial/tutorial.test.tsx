import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { installTestStorage } from '@/test-utils/storage';
import { Tutorial, TutorialHelpEntry } from '@/components/tutorial/Tutorial';
import { TOUR_STEPS, type TourStep } from './tourSteps';
import {
  TOUR_SEEN_KEY,
  findTargetBox,
  hasSeenTour,
  markTourSeen,
  placeInCorner,
  placePopover,
  shouldAutoOpenTour,
} from './tourState';
import { useTutorial } from './useTutorial';
import { NO_PROGRESS, nextProgress, type PracticeCanvas } from './practice';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const viewport = { width: 1024, height: 768 };

const setWebdriver = (value: boolean | undefined) =>
  Object.defineProperty(navigator, 'webdriver', { configurable: true, value });

/** Adds an element with a `data-tour` mark and a fixed place on screen. */
const addTarget = (name: string, box: { left: number; top: number; width: number; height: number }) => {
  const element = document.createElement('button');
  element.setAttribute('data-tour', name);
  element.getBoundingClientRect = () => ({
    ...box, x: box.left, y: box.top, right: box.left + box.width, bottom: box.top + box.height, toJSON: () => box,
  });
  document.body.append(element);
  return element;
};

const steps: TourStep[] = [
  { id: 'one', title: 'First', text: 'No target here.', targets: [] },
  { id: 'two', title: 'Second', text: 'Points at a panel.', targets: ['[data-tour="panel"]', '[data-tour="toggle"]'] },
  { id: 'three', title: 'Third', text: 'Its target is missing.', targets: ['[data-tour="nowhere"]'] },
];

function Harness() {
  const tutorial = useTutorial();
  return (
    <>
      <button id="reopen" onClick={tutorial.start}>Reopen</button>
      <Tutorial open={tutorial.open} onClose={tutorial.close} steps={steps} />
    </>
  );
}

const dialog = () => document.querySelector('[role="dialog"]');
const button = (label: string) =>
  Array.from(document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')).find(item => item.textContent === label)!;
const click = (label: string) => act(async () => button(label).click());
const press = (key: string, shiftKey = false) => act(async () => {
  (document.activeElement ?? document.body).dispatchEvent(new KeyboardEvent('keydown', { key, shiftKey, bubbles: true }));
});

describe('tour state', () => {
  beforeEach(() => { installTestStorage(); setWebdriver(false); });
  afterEach(() => { setWebdriver(undefined); });

  it('opens by itself on first use only', () => {
    expect(hasSeenTour()).toBe(false);
    expect(shouldAutoOpenTour()).toBe(true);
    markTourSeen();
    expect(window.localStorage.getItem(TOUR_SEEN_KEY)).not.toBeNull();
    expect(shouldAutoOpenTour()).toBe(false);
  });

  it('does not open by itself in an automated browser', () => {
    setWebdriver(true);
    expect(hasSeenTour()).toBe(false);
    expect(shouldAutoOpenTour()).toBe(false);
  });

  it('does not open by itself, and does not fail, when storage is not available', () => {
    Object.defineProperty(window, 'localStorage', { configurable: true, get() { throw new Error('blocked'); } });
    expect(shouldAutoOpenTour()).toBe(false);
    expect(() => markTourSeen()).not.toThrow();
  });
});

describe('tour steps', () => {
  it('has eight to twelve steps with their own ids and data-tour targets', () => {
    expect(TOUR_STEPS.length).toBeGreaterThanOrEqual(8);
    expect(TOUR_STEPS.length).toBeLessThanOrEqual(12);
    expect(new Set(TOUR_STEPS.map(step => step.id)).size).toBe(TOUR_STEPS.length);
    for (const step of TOUR_STEPS) {
      expect(step.title).not.toBe('');
      expect(step.text).not.toBe('');
      for (const target of step.targets) expect(target).toMatch(/^\[data-tour="[a-z-]+"\]$/);
    }
  });
});

describe('steps on adding and deleting', () => {
  const ids = TOUR_STEPS.map(step => step.id);
  const byId = (id: string) => TOUR_STEPS.find(step => step.id === id)!;

  it('explains adding a step right after the library, with the mouse and the keyboard', () => {
    expect(ids.indexOf('add-step')).toBe(ids.indexOf('library') + 1);
    const step = byId('add-step');
    expect(step.text).toMatch(/drag/i);
    expect(step.text).toMatch(/Enter or Space/);
    expect(step.targets[0]).toBe('[data-tour="library"]');
  });

  it('explains deleting right after the canvas, by right click and by key', () => {
    expect(ids.indexOf('delete-step')).toBe(ids.indexOf('canvas') + 1);
    const step = byId('delete-step');
    expect(step.text).toMatch(/right-click/i);
    expect(step.text).toMatch(/Delete or Backspace/);
    expect(step.targets).toContain('[data-tour="canvas"]');
  });
});

describe('hands-on steps', () => {
  const ids = TOUR_STEPS.map(step => step.id);
  const byId = (id: string) => TOUR_STEPS.find(step => step.id === id)!;

  it('show adding, moving and connecting, and deleting on the canvas, then let the user try', () => {
    expect(['add-step', 'canvas', 'delete-step', 'try'].map(id => byId(id).practice))
      .toEqual(['watch-add', 'watch-connect', 'watch-delete', 'try']);
    // One run of practice steps, so the practice canvas is shown once.
    const practice = ids.filter(id => byId(id).practice);
    expect(ids.indexOf(practice[practice.length - 1]) - ids.indexOf(practice[0])).toBe(practice.length - 1);
    for (const id of practice.filter(id => id !== 'inspector')) {
      expect(byId(id).union).toBe(true);
      expect(byId(id).targets).toEqual(['[data-tour="library"]', '[data-tour="canvas"]']);
    }
  });

  it('shows the Inspector on the practice canvas right after the user tries, so there are always steps to select', () => {
    expect(ids.indexOf('inspector')).toBe(ids.indexOf('try') + 1);
    expect(byId('inspector').practice).toBe('watch-inspector');
    expect(byId('inspector').targets).toEqual(['[data-tour="canvas"]', '[data-tour="inspector"]']);
  });

  it('ticks a task when the practice canvas shows it was done', () => {
    let progress = nextProgress(NO_PROGRESS, { nodes: 2, edges: 0 }, { nodes: 3, edges: 0 });
    expect(progress).toEqual({ added: true, connected: false, deleted: false });
    progress = nextProgress(progress, { nodes: 3, edges: 0 }, { nodes: 3, edges: 1 });
    progress = nextProgress(progress, { nodes: 3, edges: 1 }, { nodes: 2, edges: 0 });
    expect(progress).toEqual({ added: true, connected: true, deleted: true });
    // A task stays ticked.
    expect(nextProgress(progress, { nodes: 2, edges: 0 }, { nodes: 2, edges: 0 })).toEqual(progress);
  });
});

describe('tour targets and placement', () => {
  afterEach(() => { document.body.innerHTML = ''; });

  it('uses the first target that is on screen', () => {
    expect(findTargetBox(steps[1], viewport)).toBeNull();
    addTarget('toggle', { left: 10, top: 10, width: 80, height: 30 });
    expect(findTargetBox(steps[1], viewport)).toEqual({ left: 10, top: 10, width: 80, height: 30 });
    addTarget('panel', { left: 0, top: 60, width: 250, height: 600 });
    expect(findTargetBox(steps[1], viewport)?.width).toBe(250);
  });

  it('frames all targets on screen together for a union step', () => {
    addTarget('left', { left: 0, top: 100, width: 200, height: 500 });
    addTarget('right', { left: 210, top: 80, width: 600, height: 600 });
    const step: TourStep = { id: 'u', title: 'U', text: 'U', targets: ['[data-tour="left"]', '[data-tour="right"]', '[data-tour="gone"]'], union: true };
    expect(findTargetBox(step, viewport)).toEqual({ left: 0, top: 80, width: 810, height: 600 });
  });

  it('treats hidden and off-screen targets as missing', () => {
    addTarget('panel', { left: 0, top: 0, width: 0, height: 0 });
    expect(findTargetBox(steps[1], viewport)).toBeNull();
    document.body.innerHTML = '';
    addTarget('panel', { left: 2000, top: 10, width: 100, height: 30 });
    expect(findTargetBox(steps[1], viewport)).toBeNull();
  });

  it('places the pop-up next to the target, inside the window', () => {
    const popover = { width: 320, height: 160 };
    const below = placePopover({ left: 900, top: 10, width: 80, height: 30 }, popover, viewport);
    expect(below.side).toBe('bottom');
    expect(below.top).toBe(54);
    expect(below.left + popover.width).toBeLessThanOrEqual(viewport.width - 8);
    // The pointer still points at the middle of the target.
    expect(below.left + below.pointerOffset).toBeGreaterThan(900);

    expect(placePopover({ left: 400, top: 700, width: 200, height: 40 }, popover, viewport).side).toBe('top');
    expect(placePopover({ left: 0, top: 60, width: 250, height: 700 }, popover, viewport).side).toBe('right');
    expect(placePopover({ left: 760, top: 60, width: 260, height: 700 }, popover, viewport).side).toBe('left');
  });

  it('puts the pop-up of a hands-on step in the bottom right corner', () => {
    expect(placeInCorner({ width: 320, height: 200 }, viewport)).toEqual({ left: 688, top: 552, side: null, pointerOffset: 0 });
  });

  it('centres the pop-up without a pointer when there is no target or no room', () => {
    const popover = { width: 320, height: 160 };
    expect(placePopover(null, popover, viewport)).toEqual({ left: 352, top: 304, side: null, pointerOffset: 0 });
    const large = placePopover({ left: 100, top: 60, width: 900, height: 700 }, popover, viewport);
    expect(large.side).toBeNull();
    expect(large.left).toBe(390);
  });
});

describe('tour', () => {
  let container: HTMLDivElement;
  let root: Root;
  const mount = () => act(async () => root.render(<Harness />));

  beforeEach(() => {
    installTestStorage();
    setWebdriver(false);
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    document.body.innerHTML = '';
    setWebdriver(undefined);
  });

  it('opens on first use and shows the first step', async () => {
    await mount();
    expect(dialog()?.textContent).toContain('First');
    expect(dialog()?.textContent).toContain('Step 1 of 3');
    expect(button('Back').disabled).toBe(true);
    expect(document.activeElement).toBe(button('Next'));
  });

  it('is remembered when skipped, and can be opened again', async () => {
    await mount();
    await click('Skip');
    expect(dialog()).toBeNull();
    expect(hasSeenTour()).toBe(true);

    await act(async () => root.unmount());
    root = createRoot(container);
    await mount();
    expect(dialog()).toBeNull();

    await act(async () => document.querySelector<HTMLButtonElement>('#reopen')!.click());
    expect(dialog()?.textContent).toContain('Step 1 of 3');
  });

  it('is remembered when finished', async () => {
    await mount();
    await click('Next');
    expect(dialog()?.textContent).toContain('Step 2 of 3');
    await click('Back');
    expect(dialog()?.textContent).toContain('Step 1 of 3');
    await click('Next');
    await click('Next');
    expect(hasSeenTour()).toBe(false);
    await click('Done');
    expect(dialog()).toBeNull();
    expect(hasSeenTour()).toBe(true);
  });

  it('does not open by itself in an automated browser, but opens from Help', async () => {
    setWebdriver(true);
    await mount();
    expect(dialog()).toBeNull();
    await act(async () => document.querySelector<HTMLButtonElement>('#reopen')!.click());
    expect(dialog()).not.toBeNull();
  });

  it('skips with Escape and gives the focus back', async () => {
    window.localStorage.setItem(TOUR_SEEN_KEY, 'yes');
    await mount();
    const reopen = document.querySelector<HTMLButtonElement>('#reopen')!;
    reopen.focus();
    await act(async () => reopen.click());
    expect(document.activeElement).toBe(button('Next'));
    await press('Escape');
    expect(dialog()).toBeNull();
    expect(document.activeElement).toBe(reopen);
  });

  it('gives the focus to the Help button when the element that started the tour is gone', async () => {
    window.localStorage.setItem(TOUR_SEEN_KEY, 'yes');
    const help = addTarget('help', { left: 900, top: 10, width: 60, height: 30 });
    await mount();
    const reopen = document.querySelector<HTMLButtonElement>('#reopen')!;
    const starter = document.createElement('button');
    starter.addEventListener('click', () => reopen.click());
    document.body.append(starter);
    starter.focus();
    await act(async () => starter.click());
    starter.remove();
    await press('Escape');
    expect(dialog()).toBeNull();
    expect(document.activeElement).toBe(help);
    help.remove();
  });

  it('gives the focus to the Help button when the tour was started from a window that is closing', async () => {
    window.localStorage.setItem(TOUR_SEEN_KEY, 'yes');
    const help = addTarget('help', { left: 900, top: 10, width: 60, height: 30 });
    await mount();
    const reopen = document.querySelector<HTMLButtonElement>('#reopen')!;
    const closing = document.createElement('div');
    closing.setAttribute('data-state', 'closed');
    const starter = document.createElement('button');
    starter.addEventListener('click', () => reopen.click());
    closing.append(starter);
    document.body.append(closing);
    starter.focus();
    await act(async () => starter.click());
    await press('Escape');
    expect(document.activeElement).toBe(help);
    closing.remove();
    help.remove();
  });

  it('keeps the focus inside the pop-up', async () => {
    await mount();
    await press('Tab');
    expect(document.activeElement).toBe(button('Skip'));
    await press('Tab', true);
    expect(document.activeElement).toBe(button('Next'));
    // Focus that lands on the page behind is pulled back.
    await act(async () => document.querySelector<HTMLButtonElement>('#reopen')!.focus());
    expect(document.activeElement).toBe(button('Next'));
  });

  it('frames the target of a step and points at it', async () => {
    addTarget('toggle', { left: 100, top: 10, width: 80, height: 30 });
    await mount();
    expect(document.querySelector('[data-tour-highlight]')).toBeNull();
    await click('Next');
    const highlight = document.querySelector<HTMLElement>('[data-tour-highlight]')!;
    expect(highlight.style.left).toBe('96px');
    expect(highlight.style.width).toBe('88px');
    expect(document.querySelector('[data-tour-pointer]')?.getAttribute('data-tour-pointer')).toBe('bottom');
  });

  it('shows the text without a pointer when the target is missing', async () => {
    addTarget('toggle', { left: 100, top: 10, width: 80, height: 30 });
    await mount();
    await click('Next');
    await click('Next');
    expect(dialog()?.textContent).toContain('Its target is missing.');
    expect(document.querySelector('[data-tour-highlight]')).toBeNull();
    expect(document.querySelector('[data-tour-pointer]')).toBeNull();
  });

  it('follows a target that is removed while the step is shown', async () => {
    vi.useFakeTimers();
    try {
      const target = addTarget('toggle', { left: 100, top: 10, width: 80, height: 30 });
      await mount();
      await click('Next');
      expect(document.querySelector('[data-tour-highlight]')).not.toBeNull();
      target.remove();
      await act(async () => { vi.advanceTimersByTime(400); });
      expect(document.querySelector('[data-tour-highlight]')).toBeNull();
      expect(dialog()?.textContent).toContain('Second');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('tour with the practice canvas', () => {
  let container: HTMLDivElement;
  let root: Root;
  let graph: { nodes: number; edges: number };
  let practice: PracticeCanvas & { begin: ReturnType<typeof vi.fn<PracticeCanvas['begin']>>; end: ReturnType<typeof vi.fn<PracticeCanvas['end']>> };
  const practiceSteps: TourStep[] = [
    { id: 'intro', title: 'Intro', text: 'Before.', targets: [] },
    { id: 'watch', title: 'Watch', text: 'An example.', targets: ['[data-tour="canvas"]'], union: true, corner: true, practice: 'watch-add' },
    { id: 'try', title: 'Try', text: 'Your turn.', targets: ['[data-tour="canvas"]'], union: true, corner: true, practice: 'try' },
    { id: 'after', title: 'After', text: 'Done.', targets: [] },
  ];
  const mount = (onClose = vi.fn()) =>
    act(async () => root.render(<Tutorial open onClose={onClose} steps={practiceSteps} practice={practice} demoSpeed={0} />));
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  beforeEach(() => {
    vi.useFakeTimers();
    graph = { nodes: 0, edges: 0 };
    practice = {
      begin: vi.fn(async () => {}),
      end: vi.fn(),
      clear: vi.fn(),
      addFromLibrary: vi.fn(() => null),
      moveStep: vi.fn(),
      connect: vi.fn(async () => false),
      count: () => graph,
    };
    addTarget('canvas', { left: 200, top: 60, width: 800, height: 700 });
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    document.body.innerHTML = '';
    vi.useRealTimers();
  });

  it('shows the practice canvas only during the hands-on steps', async () => {
    await mount();
    expect(practice.begin).not.toHaveBeenCalled();
    await click('Next');
    expect(practice.begin).toHaveBeenCalledOnce();
    await click('Next');
    // Still practising: the canvas is not swapped again.
    expect(practice.begin).toHaveBeenCalledOnce();
    expect(practice.end).not.toHaveBeenCalled();
    await click('Next');
    expect(practice.end).toHaveBeenCalledOnce();
  });

  it('puts the pipeline back when the tour is closed during practice', async () => {
    const onClose = vi.fn();
    await mount(onClose);
    await click('Next');
    await press('Escape');
    expect(onClose).toHaveBeenCalledWith('skipped');
    await act(async () => root.render(<Tutorial open={false} onClose={onClose} steps={practiceSteps} practice={practice} />));
    expect(practice.end).toHaveBeenCalledOnce();
  });

  it('says so when the example cannot find the library items, and can replay it', async () => {
    await mount();
    await click('Next');
    expect(dialog()?.textContent).toContain('Showing the example on the canvas');
    await tick(5000);
    expect(dialog()?.textContent).toContain('could not be shown');
    await click('Replay');
    expect(dialog()?.textContent).toContain('Showing the example on the canvas');
  });

  it('lets the user work on the framed area and ticks each task', async () => {
    await mount();
    await click('Next');
    await click('Next');
    const overlay = document.querySelector<HTMLElement>('[data-tour-overlay]')!;
    expect(overlay.style.pointerEvents).toBe('none');
    expect(document.querySelectorAll('[data-tour-shield]')).toHaveLength(4);
    const done = () => Array.from(document.querySelectorAll('[data-tour-task]'))
      .filter(task => task.getAttribute('data-done') === 'true')
      .map(task => task.getAttribute('data-tour-task'));
    expect(done()).toEqual([]);
    graph = { nodes: 1, edges: 0 };
    await tick(300);
    graph = { nodes: 2, edges: 1 };
    await tick(300);
    expect(done()).toEqual(['added', 'connected']);
    graph = { nodes: 1, edges: 0 };
    await tick(300);
    expect(done()).toEqual(['added', 'connected', 'deleted']);
  });
});

describe('help entry', () => {
  it('starts the tour', async () => {
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    const onStart = vi.fn();
    try {
      await act(async () => root.render(<TutorialHelpEntry onStart={onStart} />));
      await act(async () => container.querySelector('button')!.click());
      expect(onStart).toHaveBeenCalledOnce();
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

describe('steps about a panel', () => {
  let container: HTMLDivElement;
  let root: Root;
  const panelSteps: TourStep[] = [
    { id: 'intro', title: 'Intro', text: 'Before.', targets: [] },
    {
      id: 'chat',
      title: 'Chat',
      text: 'The chat panel.',
      targets: ['[data-tour="chat"]', '[data-tour="chat-toggle"]'],
      opens: [{ click: '[data-tour="chat-toggle"]', unless: '[data-tour="chat"]' }],
    },
  ];
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  beforeEach(() => {
    vi.useFakeTimers();
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    document.body.innerHTML = '';
    vi.useRealTimers();
  });

  it('every step about a closable panel opens it', () => {
    for (const id of ['library', 'chat', 'inspector', 'run']) {
      expect(TOUR_STEPS.find(step => step.id === id)?.opens?.length).toBeGreaterThan(0);
    }
  });

  it('clicks the button of a closed panel, and frames the panel once it is open', async () => {
    const toggle = addTarget('chat-toggle', { left: 700, top: 10, width: 60, height: 30 });
    const onToggle = vi.fn(() => addTarget('chat', { left: 760, top: 50, width: 260, height: 700 }));
    toggle.addEventListener('click', onToggle);
    await act(async () => root.render(<Tutorial open onClose={vi.fn()} steps={panelSteps} demoSpeed={0} />));
    await click('Next');
    await tick(1000);
    expect(onToggle).toHaveBeenCalledOnce();
    await tick(400);
    const frame = document.querySelector<HTMLElement>('[data-tour-highlight]')!;
    expect(frame.style.width).toBe(`${260 + 8}px`);
    // The pointer is gone once the panel is open.
    expect(document.querySelector('[data-tour-pointer-layer]')).toBeNull();
  });

  it('opens the Inspector, then selects one step of each type on the canvas', async () => {
    const inspectorStep = TOUR_STEPS.find(step => step.id === 'inspector')!;
    const toggle = addTarget('inspector-toggle', { left: 600, top: 10, width: 60, height: 30 });
    let inspector: HTMLElement | null = null;
    toggle.addEventListener('click', () => {
      inspector = addTarget('inspector', { left: 760, top: 50, width: 260, height: 700 });
    });
    const clicked: string[] = [];
    // A Destination is first on the page, but a Source is shown first. There is no Flow step.
    ['destination', 'task', 'source'].forEach((type, position) => {
      const node = addTarget(`node-${type}`, { left: 100 + position * 200, top: 300, width: 150, height: 60 });
      node.classList.add('react-flow__node');
      node.dataset.id = type;
      const body = document.createElement('div');
      body.dataset.stepType = type;
      node.append(body);
      node.addEventListener('click', () => clicked.push(type));
    });
    await act(async () => root.render(<Tutorial open onClose={vi.fn()} steps={[panelSteps[0], inspectorStep]} demoSpeed={0} />));
    await click('Next');
    await tick(1000);
    expect(inspector).not.toBeNull();
    expect(clicked).toEqual(['source', 'task', 'destination']);
    expect(document.querySelector('[data-tour-type-caption]')?.getAttribute('data-tour-type-caption')).toBe('destination');
    expect(dialog()?.textContent).toContain('A Destination describes');
    await click('Replay');
    await tick(1000);
    expect(clicked).toHaveLength(6);
  });

  it('says so when there is no step to show in the Inspector', async () => {
    const inspectorStep = TOUR_STEPS.find(step => step.id === 'inspector')!;
    addTarget('inspector', { left: 760, top: 50, width: 260, height: 700 });
    await act(async () => root.render(<Tutorial open onClose={vi.fn()} steps={[panelSteps[0], inspectorStep]} demoSpeed={0} />));
    await click('Next');
    await tick(1000);
    expect(dialog()?.textContent).toContain('Add a step to the canvas');
  });

  it('does not click when the panel is already open', async () => {
    const toggle = addTarget('chat-toggle', { left: 700, top: 10, width: 60, height: 30 });
    addTarget('chat', { left: 760, top: 50, width: 260, height: 700 });
    const onToggle = vi.fn();
    toggle.addEventListener('click', onToggle);
    await act(async () => root.render(<Tutorial open onClose={vi.fn()} steps={panelSteps} demoSpeed={0} />));
    await click('Next');
    await tick(1000);
    expect(onToggle).not.toHaveBeenCalled();
  });
});
