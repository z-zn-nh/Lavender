// Provisional W5j defaults; the timeout bounds one request, not a Router turn.
export const HEARTBEAT_POLL_MS = 5_000;
export const HEARTBEAT_TIMEOUT_MS = 3_000;

type HeartbeatClock = {
  now(): number;
  setTimeout(callback: () => void, delay: number): number;
  clearTimeout(timer: number): void;
};

const browserClock: HeartbeatClock = {
  now: () => performance.now(),
  setTimeout: (callback, delay) => window.setTimeout(callback, delay),
  clearTimeout: timer => window.clearTimeout(timer),
};

export async function probeCore(base: string, signal: AbortSignal): Promise<boolean> {
  const response = await fetch(`${base}/heartbeat`, { signal, cache: "no-store" });
  if (!response.ok) return false;
  const body = await response.json();
  return body?.ok === true;
}

export function watchCoreHeartbeat(
  probe: (signal: AbortSignal) => Promise<boolean>,
  onUnresponsive: (value: boolean) => void,
  clock = browserClock,
) {
  let connected: boolean | null = null;
  let unresponsive = false;
  let disposed = false;
  let timer: number | undefined;
  let active: AbortController | undefined;

  function publish(next: boolean) {
    if (next !== unresponsive) {
      unresponsive = next;
      onUnresponsive(next);
    }
  }

  function cancel() {
    if (timer !== undefined) clock.clearTimeout(timer);
    timer = undefined;
    const previous = active;
    active = undefined;
    previous?.abort();
  }

  function poll() {
    if (disposed || connected === false) return;
    const request = active = new AbortController();
    const deadline = clock.now() + HEARTBEAT_TIMEOUT_MS;
    const settle = (ok: boolean) => {
      if (active !== request) return;
      if (timer !== undefined) clock.clearTimeout(timer);
      active = undefined;
      timer = clock.setTimeout(poll, HEARTBEAT_POLL_MS);
      publish(!ok || clock.now() >= deadline);
    };
    timer = clock.setTimeout(() => {
      settle(false);
      request.abort();
    }, HEARTBEAT_TIMEOUT_MS);
    void probe(request.signal).then(settle, () => settle(false));
  }

  poll();
  return {
    setConnected(next: boolean) {
      if (disposed || next === connected) return;
      connected = next;
      cancel();
      // A new connection must earn a fresh heartbeat; ignore old responses.
      if (next) poll();
      else publish(true);
    },
    dispose() {
      disposed = true;
      cancel();
    },
  };
}
