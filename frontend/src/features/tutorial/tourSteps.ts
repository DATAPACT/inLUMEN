// The steps of the first-use tour, as data.
//
// Each step points at one element of the app. `targets` is a list of CSS
// selectors, tried in order; the first one that is on screen is highlighted.
// A later selector is a fallback, for example the header button of a panel
// that is closed. With no target on screen the text is shown in the middle
// of the window without a pointer.
//
// Elements are marked in the app with a `data-tour` attribute.
//
// Steps with `practice` use the practice canvas (see practice.ts): the tour
// builds a small example pipeline on the real canvas, then the user tries.

import type { PracticeKind } from './practice';

export type TourStep = {
  id: string;
  title: string;
  text: string;
  targets: string[];
  /** Frame all targets that are on screen together, instead of the first one. */
  union?: boolean;
  /** Put the pop-up in the bottom right corner of the window, out of the way of the canvas. */
  corner?: boolean;
  practice?: PracticeKind;
};

const mark = (name: string) => `[data-tour="${name}"]`;

/** Library and canvas, framed together in the hands-on steps. */
const WORKSPACE = [mark('library'), mark('canvas')];

export const TOUR_STEPS: TourStep[] = [
  {
    id: 'welcome',
    title: 'Welcome to inLUMEN',
    text: 'In inLUMEN you design a data pipeline as a graph of steps. This short tour shows the main parts of the workspace. On a practice canvas it builds a small pipeline, Source → Task → Destination, and then you try it yourself. You can skip the tour at any time and open it again from Help.',
    targets: [],
  },
  {
    id: 'library',
    title: 'Component library',
    text: 'The left panel lists the building blocks of a pipeline, such as sources, tasks and destinations. The Library button in the header shows or hides this panel.',
    targets: [mark('library'), mark('library-toggle')],
  },
  {
    id: 'add-step',
    title: 'Add a step',
    text: 'Watch: Source, Task and Destination are dragged from the library and dropped on the canvas. This is a practice canvas: nothing on it is saved, and your own pipeline comes back when the tour moves on. Without a mouse, move to a library item with Tab and press Enter or Space.',
    targets: WORKSPACE,
    union: true,
    corner: true,
    practice: 'watch-add',
  },
  {
    id: 'canvas',
    title: 'Move and connect steps',
    text: 'Drag a step to move it. To connect two steps, drag from the dot on the right side of one step to the dot on the left side of the next.',
    targets: WORKSPACE,
    union: true,
    corner: true,
    practice: 'watch-connect',
  },
  {
    id: 'delete-step',
    title: 'Delete a step',
    text: 'Right-click a step and choose Delete step; its connections are deleted with it. You can also select one or more steps and press Delete or Backspace. Undo brings a deleted step back.',
    targets: WORKSPACE,
    union: true,
    corner: true,
    practice: 'watch-delete',
  },
  {
    id: 'try',
    title: 'Your turn',
    text: 'Now try it on the practice canvas. Each task is ticked when you have done it. Click Next when you are ready.',
    targets: WORKSPACE,
    union: true,
    corner: true,
    practice: 'try',
  },
  {
    id: 'chat',
    title: 'Chat',
    text: 'Describe the pipeline you want in plain words, and the assistant draws it on the canvas. The chat needs a language model, which you set up in Settings. The Chat button in the header opens this panel.',
    targets: [mark('chat'), mark('chat-toggle')],
  },
  {
    id: 'inspector',
    title: 'Inspector',
    text: 'Select a step on the canvas to see and change its settings in the Inspector. The Inspector button in the header opens this panel.',
    targets: [mark('inspector'), mark('inspector-toggle')],
  },
  {
    id: 'canvas-actions',
    title: 'Save, import and export',
    text: 'Save stores the pipeline as a named version. JSON downloads the project as a file. Import loads a Project JSON file, an inLUMEN bundle ZIP, an Argo Workflows file or a ZIP of code.',
    targets: [mark('canvas-actions')],
  },
  {
    id: 'run',
    title: 'Code and Run',
    text: 'The Run tab of the left panel generates code for the steps and runs the pipeline. The results and output files of a run are shown there too.',
    targets: [mark('run-tab'), mark('library-toggle')],
  },
  {
    id: 'help',
    title: 'Help',
    text: 'Help has short tips for working in inLUMEN. You can start this tour again from there at any time.',
    targets: [mark('help')],
  },
];

/** The tasks of the "Your turn" step. */
export const TRY_TASKS = [
  { key: 'added', text: 'Drag a step from the library onto the canvas.' },
  { key: 'connected', text: 'Connect two steps: drag from the dot on the right of one step to the dot on the left of another.' },
  { key: 'deleted', text: 'Delete a step: right-click it and choose Delete step.' },
] as const;
