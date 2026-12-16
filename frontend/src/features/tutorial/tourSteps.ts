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
// Steps with `opens` are about a panel that may be closed: the tour first
// clicks the buttons that open it, with its pointer (see reveal.ts).
//
// Steps with `practice` use the practice canvas (see practice.ts): the tour
// builds a small example pipeline on the real canvas, then the user tries.

import type { PracticeKind } from './practice';
import type { RevealClick, StepTypeShown } from './reveal';

export type TourStep = {
  id: string;
  title: string;
  text: string;
  targets: string[];
  /** Frame all targets that are on screen together, instead of the first one. */
  union?: boolean;
  /**
   * Put the pop-up in the bottom right corner of the window (or bottom left
   * with 'left'), out of the way of the canvas, while the step shows something on it.
   */
  corner?: boolean | 'left';
  practice?: PracticeKind;
  /** Clicks that open the panel of the step, made by the tour when the panel is closed. */
  opens?: RevealClick[];
  /** Select one step of each of these types in turn, after `opens`. */
  stepTypes?: StepTypeShown[];
};

const mark = (name: string) => `[data-tour="${name}"]`;

/** Opens the component library with the Library button of the header. */
const OPEN_LIBRARY: RevealClick = { click: mark('library-toggle'), unless: mark('library') };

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
    opens: [OPEN_LIBRARY],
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
    id: 'inspector',
    title: 'Inspector',
    text: 'Select a step on the canvas to see and change its settings in the Inspector. The settings depend on the type of step: watch one step of each type being selected on the practice canvas. The Inspector button in the header opens this panel.',
    // The canvas and the Inspector together, so the step being selected and its settings are both in view.
    targets: [mark('canvas'), mark('inspector')],
    union: true,
    // Bottom left, out of the way of the steps on the canvas and of the Inspector.
    corner: 'left',
    // On the practice canvas, with one step of each type, so there is always something to show.
    practice: 'watch-inspector',
    opens: [{ click: mark('inspector-toggle'), unless: mark('inspector') }],
    // The Inspector shows other settings for each type of step: one of each
    // type on the canvas is selected in turn.
    stepTypes: [
      { type: 'source', label: 'Source', caption: 'A Source describes the data that comes in, such as an uploaded file, and how to connect to it.' },
      { type: 'task', label: 'Task', caption: 'A Task has its code, and one or more outputs. Each connected step gets the file of the output it is connected to.' },
      { type: 'flow', label: 'Flow', caption: 'A Flow step controls scheduling and routing, such as a condition or a parallel map. It does not change the data.' },
      { type: 'subpipeline', label: 'Sub-pipeline', caption: 'A sub-pipeline runs a saved reusable pipeline. Its definition cannot be edited here.' },
      { type: 'destination', label: 'Destination', caption: 'A Destination describes where the results go, and how to connect to it.' },
    ],
  },
  {
    id: 'chat',
    title: 'Chat',
    text: 'Describe the pipeline you want in plain words, and the assistant draws it on the canvas. The chat needs a language model, which you set up in Settings. The Chat button in the header opens this panel.',
    targets: [mark('chat'), mark('chat-toggle')],
    opens: [{ click: mark('chat-toggle'), unless: mark('chat') }],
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
    text: 'The Run tab of the left panel, opened here, generates code for the steps and runs the pipeline. The results and output files of a run are shown there too.',
    // The whole left panel, with the Run tab open in it.
    targets: [mark('library'), mark('library-toggle')],
    opens: [OPEN_LIBRARY, { click: mark('run-tab'), unless: `${mark('run-tab')}[data-state="active"]` }],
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
