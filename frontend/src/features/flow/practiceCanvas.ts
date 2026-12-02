// Practice canvas: while the guided tour shows how to add, connect and delete
// steps, the canvas holds a throw-away pipeline. Nothing of it may reach the
// server: graph writes are answered here without a request, and other writes
// that would store the practice pipeline (versions, overview) are refused.
// The user's own pipeline is kept in the canvas component and put back when
// practice ends; the server copy is never touched.

let active = false;

export const isPracticeCanvasActive = () => active;

export function setPracticeCanvasActive(next: boolean): void {
  active = next;
}

/** Graph edits of the canvas itself: answered as done, without a request. */
const CANVAS_EDIT = /^\/api\/(graph\/|pipeline\/(graph|history\/restore)(\/|$))/;

export class PracticeCanvasError extends Error {
  constructor() {
    super('Not saved: the practice canvas of the guided tour is open. Your own pipeline comes back when the tour ends.');
    this.name = 'PracticeCanvasError';
  }
}

/**
 * The answer to a graph write made while practice is on: a successful empty
 * answer for edits of the canvas, an error for anything else. Null when
 * practice is off and the request goes to the server as usual.
 */
export function practiceAnswer(path: string): Promise<Response> | null {
  if (!active) return null;
  if (CANVAS_EDIT.test(path)) {
    // deleted_count: the edge delete checks that something was deleted.
    return Promise.resolve(new Response(JSON.stringify({ ok: true, deleted_count: 1 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));
  }
  return Promise.reject(new PracticeCanvasError());
}
