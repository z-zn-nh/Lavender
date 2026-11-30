import type { LavenderEvent, ProviderWait } from "./api";
import { getActivity, getEvents, websocketUrl } from "./api.ts";
import type { ActivityEvent } from "./activity";

const STORAGE_KEY = "lavender.last_event_id";
const RECONNECT_MIN_MS = 1000;
const RECONNECT_MAX_MS = 30000;
const MAX_SEEN = 5000;

function readCursor(): number {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const value = raw === null ? 0 : Number.parseInt(raw, 10);
    return Number.isFinite(value) && value > 0 ? value : 0;
  } catch {
    return 0;
  }
}

function writeCursor(id: number): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, String(id));
  } catch {
    // localStorage can be unavailable; the in-memory cursor still works.
  }
}

export type EventListener = (event: LavenderEvent) => void;
export type ActivityListener = (event: ActivityEvent) => void;
export type ConnectionListener = (connected: boolean) => void;

export interface ReplayCompleteFrame {
  type: "replay_complete";
  cursor: number | null;
  count: number;
}

export class EventStream {
  private readonly listeners = new Set<EventListener>();
  private readonly activityListeners = new Set<ActivityListener>();
  private readonly providerWaitListeners = new Set<(waits: ProviderWait[]) => void>();
  private readonly replayCompleteListeners = new Set<(frame: ReplayCompleteFrame) => void>();
  private readonly seen = new Set<number>();
  private cursor: number;
  // Transient: deliberately not persisted, so a core restart simply starts over.
  private activityCursor = 0;
  private socket: WebSocket | null = null;
  private timer: number | null = null;
  private attempt = 0;
  private stopped = false;
  private connectionListener: ConnectionListener | null = null;

  constructor(cursor: number = readCursor()) {
    this.cursor = cursor;
  }

  get lastEventId(): number {
    return this.cursor;
  }

  on(listener: EventListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  onActivity(listener: ActivityListener): () => void {
    this.activityListeners.add(listener);
    return () => {
      this.activityListeners.delete(listener);
    };
  }

  onProviderWaits(listener: (waits: ProviderWait[]) => void): () => void {
    this.providerWaitListeners.add(listener);
    return () => { this.providerWaitListeners.delete(listener); };
  }

  onReplayComplete(listener: (frame: ReplayCompleteFrame) => void): () => void {
    this.replayCompleteListeners.add(listener);
    return () => { this.replayCompleteListeners.delete(listener); };
  }

  async start(): Promise<void> {
    if (this.stopped) return;
    try {
      await this.catchUp();
    } catch {
      // Continue over WebSocket even if HTTP history is unavailable.
    }
    if (!this.stopped) this.connect();
  }

  onConnection(listener: ConnectionListener): void {
    this.connectionListener = listener;
  }

  close(): void {
    this.stopped = true;
    if (this.timer !== null) {
      window.clearTimeout(this.timer);
      this.timer = null;
    }
    const socket = this.socket;
    this.socket = null;
    if (socket !== null) {
      socket.onopen = null;
      socket.onmessage = null;
      socket.onerror = null;
      socket.onclose = null;
      try {
        socket.close();
      } catch {
        // Already closed.
      }
    }
    this.listeners.clear();
    this.activityListeners.clear();
    this.providerWaitListeners.clear();
    this.replayCompleteListeners.clear();
    this.connectionListener = null;
  }

  private async catchUp(): Promise<void> {
    await this.catchUpActivity();
    for (;;) {
      const before = this.cursor;
      const page = await getEvents(before);
      if (before > 0 && page.events.length === 0 && (await this.serverWasReset(before))) continue;
      for (const event of page.events) this.deliver(event);
      if (page.events.length === 0 || this.cursor <= before) return;
    }
  }

  // Only a reconnecting client has an activity cursor; a fresh one wants live only.
  private async catchUpActivity(): Promise<void> {
    if (this.activityCursor <= 0) return;
    try {
      const page = await getActivity(this.activityCursor);
      for (const frame of page.activities as ActivityEvent[]) this.deliverActivity(frame);
    } catch {
      // The activity feed is best-effort; the socket reconnect will retry.
    }
  }

  // core.db was rebuilt: the server's newest id is below our cursor, so replay from 0.
  private async serverWasReset(cursor: number): Promise<boolean> {
    const probe = await getEvents(0);
    const newest = probe.events.length > 0 ? probe.events[probe.events.length - 1].id : 0;
    if (probe.events.length >= 1000 || newest >= cursor) return false;
    this.cursor = 0;
    this.seen.clear();
    writeCursor(0);
    return true;
  }

  private connect(): void {
    const socket = new WebSocket(websocketUrl(this.cursor, this.activityCursor));
    this.socket = socket;
    socket.onopen = () => {
      if (this.socket !== socket) return;
      this.attempt = 0;
      this.connectionListener?.(true);
    };
    socket.onmessage = (message: MessageEvent) => {
      if (this.socket !== socket) return;
      try {
        const frame = JSON.parse(String(message.data)) as {
          type?: string;
          event?: LavenderEvent;
          activity?: ActivityEvent;
          waits?: ProviderWait[];
          cursor?: number | null;
          count?: number;
        };
        if (frame.type === "event" && frame.event !== undefined) this.deliver(frame.event);
        if (frame.type === "activity" && frame.activity !== undefined) this.deliverActivity(frame.activity);
        if (frame.type === "provider_waits" && Array.isArray(frame.waits)) {
          for (const listener of this.providerWaitListeners) listener(frame.waits);
        }
        if (frame.type === "replay_complete"
          && (frame.cursor === null || typeof frame.cursor === "number")
          && typeof frame.count === "number") {
          const marker: ReplayCompleteFrame = { type: frame.type, cursor: frame.cursor, count: frame.count };
          for (const listener of this.replayCompleteListeners) listener(marker);
        }
      } catch {
        // Ignore frames that are not Lavender events.
      }
    };
    socket.onerror = () => {
      if (this.socket !== socket) return;
      try {
        socket.close();
      } catch {
        // Already closed.
      }
    };
    socket.onclose = () => {
      if (this.socket !== socket) return;
      this.socket = null;
      for (const listener of this.providerWaitListeners) listener([]);
      this.connectionListener?.(false);
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.timer !== null) return;
    const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_MIN_MS * 2 ** this.attempt);
    this.attempt += 1;
    this.timer = window.setTimeout(() => {
      this.timer = null;
      void this.start();
    }, delay);
  }

  private deliver(event: LavenderEvent): void {
    if (this.seen.has(event.id)) return;
    this.seen.add(event.id);
    if (this.seen.size > MAX_SEEN) {
      const oldest = this.seen.values().next().value;
      if (typeof oldest === "number") this.seen.delete(oldest);
    }
    if (event.id > this.cursor) {
      this.cursor = event.id;
      writeCursor(event.id);
    }
    for (const listener of this.listeners) listener(event);
  }

  private deliverActivity(frame: ActivityEvent): void {
    if (typeof frame.seq === "number" && frame.seq > this.activityCursor) this.activityCursor = frame.seq;
    for (const listener of this.activityListeners) listener(frame);
  }
}
