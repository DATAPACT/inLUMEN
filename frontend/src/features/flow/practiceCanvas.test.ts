import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '@/lib/apiFetch';
import { getPersistenceState } from './persistenceState';
import { PracticeCanvasError, practiceAnswer, setPracticeCanvasActive } from './practiceCanvas';

describe('practice canvas', () => {
  afterEach(() => {
    setPracticeCanvasActive(false);
    vi.unstubAllGlobals();
  });

  it('lets requests through when practice is off', () => {
    expect(practiceAnswer('/api/graph/nodes')).toBeNull();
  });

  it('answers canvas edits without a request while practising', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    setPracticeCanvasActive(true);
    for (const [url, method] of [
      ['http://api.test/api/graph/nodes', 'POST'],
      ['http://api.test/api/graph/nodes/7', 'DELETE'],
      ['http://api.test/api/graph/edges', 'DELETE'],
      ['http://api.test/api/graph/nodes/position', 'POST'],
      ['http://api.test/api/pipeline/graph', 'POST'],
      ['http://api.test/api/pipeline/history/restore', 'POST'],
    ]) {
      const response = await apiFetch(url, { method });
      expect(response.ok).toBe(true);
      expect((await response.json()).deleted_count).toBe(1);
    }
    expect(fetchSpy).not.toHaveBeenCalled();
    // Nothing was queued as an unsaved write.
    expect(getPersistenceState().pending).toBe(0);
  });

  it('refuses to store the practice pipeline as a version', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    setPracticeCanvasActive(true);
    await expect(apiFetch('http://api.test/api/pipeline/versions', { method: 'POST' })).rejects.toBeInstanceOf(PracticeCanvasError);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('still reads the saved graph while practising', async () => {
    const fetchSpy = vi.fn(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchSpy);
    setPracticeCanvasActive(true);
    await apiFetch('http://api.test/api/pipeline/graph');
    expect(fetchSpy).toHaveBeenCalledOnce();
  });
});
