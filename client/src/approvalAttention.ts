import type { Approval, AttentionResponse } from "./api";

const POLL_MS = 30_000;
const MIN_REQUEST_GAP_MS = 1_000;
const REQUEST_TIMEOUT_MS = 8_000;

type PendingApproval = Pick<Approval, "id" | "conversation_id" | "task_id" | "created_at">;

export function approvalIndicator(pending: readonly PendingApproval[], snapshot: AttentionResponse | null) {
  const visible = new Map(pending.map(approval => [approval.id, approval]));
  const overdue = new Set<string>();
  for (const item of snapshot?.approvals ?? []) {
    const approval = visible.get(item.id);
    if (approval && approval.conversation_id === item.conversation_id && (approval.task_id ?? null) === item.task_id) {
      overdue.add(item.id);
    }
  }
  return { count: overdue.size, waiting: overdue.size === 0 && visible.size > 0 };
}

interface Clock {
  now(): number;
  monotonic(): number;
  setTimeout(fn: () => void, delay: number): number;
  clearTimeout(id: number): void;
}

const browserClock: Clock = {
  now: () => Date.now(),
  monotonic: () => performance.now(),
  setTimeout: (fn, delay) => window.setTimeout(fn, delay),
  clearTimeout: id => window.clearTimeout(id),
};

/** Best-effort read-only feed, independent of event replay and workspace loads. */
export function watchAttention(
  fetchAttention: (signal: AbortSignal) => Promise<AttentionResponse>,
  publish: (snapshot: AttentionResponse | null) => void,
  clock = browserClock,
) {
  let active = true; // The initial HTTP read does not need the socket to be open.
  let disposed = false;
  let requested = true;
  let thresholdMinutes = 30;
  let lastStarted = -Infinity;
  let lastStartedUtc = -Infinity;
  let pending: readonly PendingApproval[] = [];
  let timer: number | undefined;
  let flight: { controller: AbortController; timeout: number } | undefined;

  function clearTimer() {
    if (timer !== undefined) clock.clearTimeout(timer);
    timer = undefined;
  }

  function schedule() {
    clearTimer();
    if (!active || disposed || flight || (!requested && !pending.length)) return;
    const elapsed = clock.monotonic() - lastStarted;
    let delay = requested ? 0 : POLL_MS - elapsed;
    if (!requested) {
      // The local date is only a scheduling hint; only /attention can confirm eligibility.
      const utc = clock.now();
      for (const approval of pending) {
        const due = Date.parse(approval.created_at) + thresholdMinutes * 60_000;
        if (due > lastStartedUtc) delay = Math.min(delay, due - utc);
      }
    }
    timer = clock.setTimeout(load, Math.max(0, delay, MIN_REQUEST_GAP_MS - elapsed));
  }

  function load() {
    timer = undefined;
    requested = false;
    lastStarted = clock.monotonic();
    lastStartedUtc = clock.now();
    const controller = new AbortController();
    const finish = (snapshot: AttentionResponse | null) => {
      if (flight?.controller !== controller) return; // Disconnected, disposed, or timed out.
      clock.clearTimeout(flight.timeout);
      flight = undefined;
      if (snapshot) thresholdMinutes = snapshot.threshold_minutes;
      publish(snapshot);
      schedule();
    };
    const timeout = clock.setTimeout(() => {
      controller.abort();
      finish(null);
    }, REQUEST_TIMEOUT_MS);
    flight = { controller, timeout };
    void fetchAttention(controller.signal).then(finish, () => finish(null));
  }

  function stop() {
    clearTimer();
    const old = flight;
    flight = undefined;
    if (old) {
      clock.clearTimeout(old.timeout);
      old.controller.abort();
    }
  }

  const refresh = () => {
    requested = true;
    schedule();
  };
  schedule();
  return {
    refresh,
    setPending(approvals: readonly PendingApproval[]) {
      pending = approvals.filter(approval => !approval.id.startsWith("demo-"));
      schedule();
    },
    setConnected(connected: boolean) {
      if (disposed) return;
      active = connected;
      if (connected) refresh();
      else {
        stop();
        publish(null);
      }
    },
    dispose() {
      disposed = true;
      stop();
    },
  };
}
