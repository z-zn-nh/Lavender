import { useCallback, useEffect, useRef, useState } from "react";
import { getThreadEvents } from "./api";
import type { LavenderEvent } from "./api";
import { createThreadEventSyncRunner, mergeThreadEvents } from "./v5WorkspaceModel";
import type { ThreadEventSyncRunner } from "./v5WorkspaceModel";

const initial = { threadId: null as string | null, events: [] as LavenderEvent[], loading: false, failed: false, hasMore: false };

export function useThreadContextEvents(threadId: string | null, resultCursor: number, connected: boolean) {
  const runner = useRef<ThreadEventSyncRunner | null>(null);
  const [state, setState] = useState(initial);
  const refresh = useCallback(() => { void runner.current?.trigger("incremental"); }, []);
  useEffect(() => {
    if (!threadId) return;
    setState({ ...initial, threadId, loading: true });
    const update = (patch: Partial<typeof initial>) => setState(current => current.threadId === threadId ? { ...current, ...patch } : current);
    const relevant = (rows: LavenderEvent[]) => rows.filter(row => row.kind === "result.created" || row.kind === "runs.created");
    const sync = createThreadEventSyncRunner({
      fetchPage: (after, limit, signal) => getThreadEvents(threadId, after, limit, signal),
      onReplaceEvents: rows => update({ events: relevant(rows) }),
      onAppendEvents: rows => setState(current => current.threadId === threadId
        ? { ...current, events: mergeThreadEvents(current.events, relevant(rows)) } : current),
      onHasMoreChange: hasMore => update({ hasMore }),
      onLoadingChange: loading => update({ loading }),
      onErrorChange: error => update({ failed: Boolean(error) }),
    });
    runner.current = sync;
    return () => { sync.dispose(); runner.current = null; };
  }, [threadId]);
  useEffect(refresh, [threadId, resultCursor, connected, refresh]);
  const view = state.threadId === threadId ? state : { ...initial, loading: Boolean(threadId) };
  return { ...view, refresh };
}
