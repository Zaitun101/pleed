/**
 * Persistent outbox: everything the page produces lands here first (IndexedDB, survives
 * service-worker restarts and a daemon that is down) and is uploaded in order.
 *
 * Order, per session: the `session_start` batch first (the daemon answers 409 to anything
 * that arrives before it), then by time (`t`), events before chunks of the same time, then
 * enqueue order.
 *
 * Cap: an audio chunk that does not fit is refused, and so is every later chunk of the same
 * stream (the daemon cannot use chunks after a gap in a stream; a refused chunk 0 means the
 * stream has no WebM header at all). The session is flagged, and a
 * `{type:"raw", kind:"lost_audio"}` event goes out at the next successful upload. Events are
 * never refused: they are small and speaker attribution depends on them.
 *
 * Size: a `session_start` is stored in a record of its own, other events in records of at most
 * `EVENTS_RECORD_MAX_BYTES` (a big pre-consent flush never becomes one request the daemon refuses).
 * A `session_start` the daemon refuses for good flags the session like lost audio (badge `!`).
 *
 * Failures: a network, auth or protocol error stops the drain. A 5xx on one session skips to
 * the next session; an item that has failed with 5xx for `GIVE_UP_AFTER_MS`, while other items do
 * get through, is given up on (a given-up chunk ends its stream like a refused one: sticky, and the
 * `lost_audio` marker goes out). A 4xx the daemon will never accept drops the item.
 */

import { DaemonError, type UploadOutcome } from "./api";
import { splitBySize } from "../shared/batches";
import { validateEvent, type ProtocolEvent } from "../shared/protocol";

export const DB_NAME = "pleed";
export const CAP_BYTES = 500 * 1024 * 1024;
export const BACKOFF_START_MS = 1000;
export const BACKOFF_MAX_MS = 30_000;
/** An item that keeps failing with 5xx while other items get through is given up on after this
 *  long (counted from its first failure; any success of its session starts the count again). */
export const GIVE_UP_AFTER_MS = 10 * 60 * 1000;
/** Uploaded items between two `keepAlive` calls. */
export const KEEP_ALIVE_EVERY = 5;
/** A lost-audio flag of a session whose end never arrived is forgotten after this long. */
export const LOST_FLAG_TTL_MS = 24 * 3600 * 1000;
/** Events are stored (and posted) in records of at most this many bytes of JSON, far below the
 *  daemon's request limit; one event larger than this still goes alone. */
export const EVENTS_RECORD_MAX_BYTES = 1024 * 1024;

/** The part of the daemon client the outbox needs. */
export interface UploadApi {
  postEvents(sid: string, events: ProtocolEvent[], batchId?: string): Promise<UploadOutcome>;
  putChunk(sid: string, stream: string, seq: number, t: number, bytes: Uint8Array): Promise<UploadOutcome>;
}

export interface OutboxOptions {
  name?: string;
  capBytes?: number;
  now?: () => number;
  /** Called every few uploaded items: a cheap extension API call keeps a service worker running
   *  through a long drain (fetch and IndexedDB activity alone do not). */
  keepAlive?: () => void | Promise<void>;
}

type StoreName = "events" | "chunks";

interface EventsRecord {
  id?: number;
  sid: string;
  t: number;
  size: number;
  batch: string;
  events: ProtocolEvent[];
  /** The batch holds the session's `session_start`. */
  start: boolean;
}

interface ChunkRecord {
  id?: number;
  sid: string;
  stream: string;
  seq: number;
  t: number;
  size: number;
  bytes: Uint8Array;
}

/** A session that lost audio: which streams are refused, and whether its end has been delivered. */
interface LostInfo {
  sid: string;
  streams: string[];
  since: number;
  ended: boolean;
  /** The daemon refused the session's `session_start` for good: nothing of it can be stored. The
   *  flag stays (badge `!`) until it expires. */
  startRejected?: boolean;
}

/** What the outbox keeps in memory about a stored item; the bytes stay in IndexedDB. */
interface Header {
  store: StoreName;
  id: number;
  sid: string;
  t: number;
  size: number;
  start: boolean;
  /** Chunks only: which stream and seq. */
  stream?: string;
  seq?: number;
  failingSince?: number;
}

const request = <T>(r: IDBRequest<T>): Promise<T> =>
  new Promise((resolve, reject) => {
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error ?? new Error("IndexedDB request failed"));
  });

const transactionDone = (tx: IDBTransaction): Promise<void> =>
  new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error("IndexedDB transaction failed"));
    tx.onabort = () => reject(tx.error ?? new Error("IndexedDB transaction aborted"));
  });

export const DB_VERSION = 3;
/** Small per-item records (`HeaderRecord`), read on every start instead of the items themselves. */
const HEADERS = "headers";

/** What is stored in `headers` for each item of `events` / `chunks` (same transaction as the item). */
interface HeaderRecord {
  key: string; // `${store}:${id}`
  store: StoreName;
  id: number;
  sid: string;
  t: number;
  size: number;
  start: boolean;
  stream?: string;
  seq?: number;
  /** Epoch ms of the first 5xx of the item's current failure streak. */
  failingSince?: number;
}

const headerKey = (store: StoreName, id: number) => `${store}:${id}`;

function headerOf(store: StoreName, id: number, record: EventsRecord | ChunkRecord): HeaderRecord {
  const chunk = store === "chunks" ? (record as ChunkRecord) : null;
  return {
    key: headerKey(store, id),
    store,
    id,
    sid: record.sid,
    t: record.t,
    size: record.size,
    start: store === "events" && (record as EventsRecord).start === true,
    ...(chunk ? { stream: chunk.stream, seq: chunk.seq } : {}),
  };
}

function openDatabase(name: string): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const opening = indexedDB.open(name, DB_VERSION);
    opening.onupgradeneeded = (event) => {
      const db = opening.result;
      for (const store of ["events", "chunks"]) {
        if (!db.objectStoreNames.contains(store)) db.createObjectStore(store, { keyPath: "id", autoIncrement: true });
      }
      // Sessions that lost audio (v2): survives service-worker restarts.
      if (!db.objectStoreNames.contains("lost")) db.createObjectStore("lost", { keyPath: "sid" });
      // Item headers (v3): a start reads these, not the audio. Items of an older database get theirs
      // now, once (this reads them whole, one at a time).
      if (!db.objectStoreNames.contains(HEADERS)) {
        const headers = db.createObjectStore(HEADERS, { keyPath: "key" });
        if (event.oldVersion > 0) {
          const tx = opening.transaction!;
          for (const store of ["events", "chunks"] as const) {
            const cursorRequest = tx.objectStore(store).openCursor();
            cursorRequest.onsuccess = () => {
              const cursor = cursorRequest.result;
              if (!cursor) return;
              headers.put(headerOf(store, cursor.primaryKey as number, cursor.value as EventsRecord | ChunkRecord));
              cursor.continue();
            };
          }
        }
      }
    };
    opening.onsuccess = () => {
      const db = opening.result;
      db.onversionchange = () => db.close();
      resolve(db);
    };
    opening.onerror = () => reject(opening.error ?? new Error("cannot open IndexedDB"));
  });
}

const eventsSize = (events: unknown): number => new TextEncoder().encode(JSON.stringify(events)).length;

export class Outbox {
  /** Called when the daemon has taken an audio chunk of a session. */
  onAudioStored?: (sid: string) => void;
  private readonly headers = new Map<string, Header>();
  private readonly pending = new Map<string, number>(); // queued items per session
  private readonly lost = new Map<string, LostInfo>();
  /** Items in a failure streak, per session (cleared by any success of the session). */
  private readonly failing = new Map<string, Set<Header>>();
  private total = 0;
  private failures = 0;
  private dropped = 0;
  private unknownSession = 0;
  private uploaded = 0;
  private inflight: Promise<void> | null = null;

  private constructor(
    private readonly db: IDBDatabase,
    private readonly capBytes: number,
    private readonly now: () => number,
    private readonly keepAlive?: () => void | Promise<void>,
  ) {}

  /** Opens the database and learns what an earlier run left in it. */
  static async open(options: OutboxOptions = {}): Promise<Outbox> {
    const db = await openDatabase(options.name ?? DB_NAME);
    const outbox = new Outbox(db, options.capBytes ?? CAP_BYTES, options.now ?? Date.now, options.keepAlive);
    await outbox.scan();
    return outbox;
  }

  /** Bytes waiting to be uploaded (audio and events). */
  bytes(): number {
    return this.total;
  }

  pendingCount(): number {
    return this.headers.size;
  }

  /** Items given up on (the daemon refused them for good, or they failed with 5xx too often),
   *  plus events the page sent that the daemon would refuse. */
  droppedCount(): number {
    return this.dropped;
  }

  /** Uploads the daemon answered with `unknown_session` (it never saw that session's start). */
  unknownSessionCount(): number {
    return this.unknownSession;
  }

  /** Sessions that lost audio at the cap and are not completely delivered yet, and sessions whose
   *  start the daemon refused (for a day). */
  lostAudioSessions(): string[] {
    const now = this.now();
    return [...this.lost.values()]
      .filter((info) => !info.startRejected || now - info.since <= LOST_FLAG_TTL_MS)
      .map((info) => info.sid);
  }

  /** How long to wait before the next `drain` after failures: 0, 1 s, 2 s, 4 s ... 30 s. */
  retryDelayMs(): number {
    if (this.failures === 0) return 0;
    return Math.min(BACKOFF_MAX_MS, BACKOFF_START_MS * 2 ** (this.failures - 1));
  }

  /** Events the daemon would refuse (see `validateEvent`) are dropped here, not queued. */
  async enqueueEvents(sid: string, events: readonly ProtocolEvent[]): Promise<void> {
    const good = events.filter((event) => {
      const problem = validateEvent(event);
      if (problem) {
        this.dropped++;
        console.warn(`pleed: dropped an invalid ${String((event as { type?: unknown })?.type)} event: ${problem}`);
      }
      return problem === null;
    });
    if (good.length === 0) return;
    await this.putEvents(sid, good);
  }

  /** `false`: not stored (the cap is reached, now or earlier for this stream); the session is flagged. */
  async enqueueChunk(sid: string, stream: string, seq: number, t: number, bytes: Uint8Array): Promise<boolean> {
    if (this.lost.get(sid)?.streams.includes(stream)) return false; // sticky: a gap ruins the stream
    const size = bytes.byteLength;
    if (this.total + size > this.capBytes) {
      await this.refuse(sid, stream, seq);
      return false;
    }
    this.total += size; // reserve first: concurrent enqueues must not overshoot the cap together
    try {
      const record: ChunkRecord = { sid, stream, seq, t, size, bytes };
      const id = await this.add("chunks", record);
      this.track({ store: "chunks", id, sid, t, size, start: false, stream, seq });
    } catch (error) {
      this.total -= size;
      throw error;
    }
    return true;
  }

  /**
   * Uploads everything, oldest first. Resolves when the outbox is empty; rejects with the
   * error that stopped it (the data stays) and counts a failure for the backoff. Calls made
   * while a drain runs share it.
   */
  drain(api: UploadApi): Promise<void> {
    this.inflight ??= this.run(api)
      .catch((error: unknown) => {
        this.failures++;
        throw error;
      })
      .finally(() => {
        this.inflight = null;
      });
    return this.inflight;
  }

  // ---- internals -----------------------------------------------------------------------

  private async run(api: UploadApi): Promise<void> {
    const blocked = new Set<string>(); // sessions that failed with 5xx in this run
    const failed: { header: Header; error: DaemonError }[] = [];
    let progress = false;
    for (;;) {
      const queues = this.snapshot().filter((queue) => !blocked.has(queue[0]!.sid));
      if (queues.length === 0) break;
      for (const queue of queues) {
        for (const header of queue) {
          try {
            await this.upload(api, header);
            progress = true;
          } catch (error) {
            if (!(error instanceof DaemonError && error.kind === "server")) throw error;
            blocked.add(header.sid); // keep this session's order: go on with the next session
            failed.push({ header, error });
            break;
          }
          if (++this.uploaded % KEEP_ALIVE_EVERY === 0) await this.ping();
        }
      }
      // Whatever was enqueued while this pass ran is in the next snapshot.
    }
    if (failed.length === 0) return;
    // A 5xx while other items got through points at that item. When nothing got through the
    // daemon is simply broken, and no item is to blame.
    if (progress) for (const { header } of failed) await this.strike(header);
    throw failed[0]!.error;
  }

  private async ping(): Promise<void> {
    try {
      await this.keepAlive?.();
    } catch {
      // keeping alive is best effort
    }
  }

  /** Per-session queues, the session with the oldest head first. */
  private snapshot(): Header[][] {
    const bySession = new Map<string, Header[]>();
    for (const header of this.headers.values()) {
      const list = bySession.get(header.sid);
      if (list) list.push(header);
      else bySession.set(header.sid, [header]);
    }
    const rank = (h: Header) => (h.store === "events" ? 0 : 1);
    const order = (a: Header, b: Header) =>
      Number(b.start) - Number(a.start) || a.t - b.t || rank(a) - rank(b) || a.id - b.id;
    const queues = [...bySession.values()];
    for (const queue of queues) queue.sort(order);
    return queues.sort((a, b) => a[0]!.t - b[0]!.t || a[0]!.id - b[0]!.id);
  }

  private async upload(api: UploadApi, header: Header): Promise<void> {
    const record = (await request(this.db.transaction(header.store).objectStore(header.store).get(header.id))) as
      | EventsRecord
      | ChunkRecord
      | undefined;
    if (!record) {
      this.forget(header);
      return;
    }
    let sessionEnded = false;
    try {
      let outcome: UploadOutcome;
      if (header.store === "events") {
        const { events, batch } = record as EventsRecord;
        outcome = await api.postEvents(header.sid, events, batch);
        sessionEnded = events.some((e) => e.type === "session_end");
      } else {
        const chunk = record as ChunkRecord;
        const bytes = chunk.bytes instanceof Uint8Array ? chunk.bytes : new Uint8Array(chunk.bytes);
        outcome = await api.putChunk(chunk.sid, chunk.stream, chunk.seq, chunk.t, bytes);
        if (outcome !== "unknown_session") this.onAudioStored?.(chunk.sid);
      }
      if (outcome === "unknown_session") {
        this.unknownSession++;
        console.warn(`pleed: the daemon does not know session ${header.sid}; ${header.store} item discarded`);
      }
    } catch (error) {
      if (!(error instanceof DaemonError)) throw new DaemonError("unreachable", String(error));
      if (error.kind !== "rejected") throw error;
      // The daemon will never take this one; keeping it would block everything behind it.
      this.dropped++;
      console.warn(`pleed: dropped ${header.store} item for ${header.sid}: ${error.message}`);
      if (header.start) await this.flagStartRejected(header.sid); // the whole session is lost: say so
    }
    await this.remove(header);
    this.failures = 0;
    await this.clearFailing(header.sid);
    await this.settleLost(header.sid, sessionEnded);
  }

  /** A success of the session: its items' failure streaks start again. */
  private async clearFailing(sid: string): Promise<void> {
    const streak = this.failing.get(sid);
    if (!streak) return;
    this.failing.delete(sid);
    for (const other of streak) {
      other.failingSince = undefined;
      if (this.headers.has(`${other.store}:${other.id}`)) await this.persistFailing(other);
    }
  }

  /** Only the small header record changes: the item (audio, events) is never rewritten. */
  private async persistFailing(header: Header): Promise<void> {
    const tx = this.db.transaction(HEADERS, "readwrite");
    const store = tx.objectStore(HEADERS);
    const record = (await request(store.get(headerKey(header.store, header.id)))) as HeaderRecord | undefined;
    if (record) store.put({ ...record, failingSince: header.failingSince });
    await transactionDone(tx);
  }

  /** A session that lost audio is done with when its end went out and nothing of it is queued. */
  private async settleLost(sid: string, sessionEnded: boolean): Promise<void> {
    const info = this.lost.get(sid);
    if (!info) return;
    if (sessionEnded && !info.ended) {
      info.ended = true;
      await this.saveLost(info);
    }
    if (info.ended && !info.startRejected && (this.pending.get(sid) ?? 0) === 0) {
      this.lost.delete(sid);
      const tx = this.db.transaction("lost", "readwrite");
      tx.objectStore("lost").delete(sid);
      await transactionDone(tx);
    }
  }

  /** One more 5xx for an item while others got through: give up once it has failed long enough. */
  private async strike(header: Header): Promise<void> {
    const now = this.now();
    header.failingSince ??= now;
    this.markFailing(header);
    if (now - header.failingSince < GIVE_UP_AFTER_MS) return this.persistFailing(header);
    this.dropped++;
    console.warn(`pleed: gave up on ${header.store} item for ${header.sid} after ${Math.round((now - header.failingSince) / 1000)} s of server errors`);
    await this.remove(header);
    if (header.start) await this.flagStartRejected(header.sid); // the whole session is lost: say so
    if (header.store === "chunks" && header.stream !== undefined) await this.giveUpStream(header.sid, header.stream, header.seq ?? 0);
    await this.settleLost(header.sid, false);
  }

  /** A chunk of the stream was given up on: the daemon cannot use anything after the gap, so the
   *  stream ends here like one refused at the cap (sticky, marker), and its queued chunks go. */
  private async giveUpStream(sid: string, stream: string, seq: number): Promise<void> {
    await this.refuse(sid, stream, seq, "upload_failed");
    for (const other of [...this.headers.values()]) {
      if (other.sid === sid && other.store === "chunks" && other.stream === stream) await this.remove(other);
    }
  }

  private async remove(header: Header): Promise<void> {
    const tx = this.db.transaction([header.store, HEADERS], "readwrite");
    tx.objectStore(header.store).delete(header.id);
    tx.objectStore(HEADERS).delete(headerKey(header.store, header.id));
    await transactionDone(tx);
    this.forget(header);
  }

  private markFailing(header: Header): void {
    const streak = this.failing.get(header.sid) ?? new Set<Header>();
    this.failing.set(header.sid, streak);
    streak.add(header);
  }

  private track(header: Header): void {
    this.headers.set(`${header.store}:${header.id}`, header);
    if (header.failingSince !== undefined) this.markFailing(header);
    this.pending.set(header.sid, (this.pending.get(header.sid) ?? 0) + 1);
  }

  private forget(header: Header): void {
    if (!this.headers.delete(`${header.store}:${header.id}`)) return;
    const streak = this.failing.get(header.sid);
    if (streak?.delete(header) && streak.size === 0) this.failing.delete(header.sid);
    this.total -= header.size;
    const left = (this.pending.get(header.sid) ?? 1) - 1;
    if (left > 0) this.pending.set(header.sid, left);
    else this.pending.delete(header.sid);
  }

  /** The stream is refused from now on; the first refusal of a session queues the daemon-side marker. */
  private async refuse(sid: string, stream: string, seq: number, reason = "outbox_full"): Promise<void> {
    let info = this.lost.get(sid);
    if (!info) {
      info = { sid, streams: [], since: this.now(), ended: false };
      this.lost.set(sid, info);
    }
    if (info.streams.includes(stream)) return;
    info.streams.push(stream); // before any await: concurrent refusals queue one marker
    await this.saveLost(info);
    const marker: ProtocolEvent = {
      type: "raw",
      t: this.now(),
      kind: "lost_audio",
      data: { reason, stream, first_seq: seq },
    };
    await this.putEvents(sid, [marker]);
  }

  private async flagStartRejected(sid: string): Promise<void> {
    const info = this.lost.get(sid) ?? { sid, streams: [], since: this.now(), ended: false };
    info.startRejected = true;
    info.since = this.now();
    this.lost.set(sid, info);
    await this.saveLost(info);
  }

  private async saveLost(info: LostInfo): Promise<void> {
    const tx = this.db.transaction("lost", "readwrite");
    tx.objectStore("lost").put({ ...info, streams: [...info.streams] });
    await transactionDone(tx);
  }

  /** Stores events in order: a `session_start` in a record of its own (it must get through before
   *  anything else of the session), the rest in records of at most `EVENTS_RECORD_MAX_BYTES`. */
  private async putEvents(sid: string, events: ProtocolEvent[]): Promise<void> {
    const starts = events.filter((e) => e.type === "session_start");
    const rest = events.filter((e) => e.type !== "session_start");
    let floor = -Infinity; // record times never go down: the records keep the events' order
    for (const group of [...starts.map((e) => [e]), ...splitBySize(rest, EVENTS_RECORD_MAX_BYTES)]) {
      floor = Math.max(floor, Math.min(...group.map((e) => this.timeOf(e))));
      await this.putRecord(sid, group, floor);
    }
  }

  private timeOf(event: ProtocolEvent): number {
    const time = (event as { t?: unknown; started_at?: unknown })[event.type === "session_start" ? "started_at" : "t"]; // session_start is the one event without `t`
    return typeof time === "number" ? time : this.now();
  }

  private async putRecord(sid: string, events: ProtocolEvent[], t: number): Promise<void> {
    const start = events.some((e) => e.type === "session_start");
    const record: EventsRecord = { sid, t, size: eventsSize(events), batch: crypto.randomUUID(), events, start };
    this.total += record.size;
    try {
      const id = await this.add("events", record);
      this.track({ store: "events", id, sid, t: record.t, size: record.size, start });
    } catch (error) {
      this.total -= record.size;
      throw error;
    }
  }

  /** Stores an item and its header in one transaction; returns the item's id. */
  private async add(store: StoreName, record: EventsRecord | ChunkRecord): Promise<number> {
    const tx = this.db.transaction([store, HEADERS], "readwrite");
    const adding = tx.objectStore(store).add(record);
    adding.onsuccess = () => tx.objectStore(HEADERS).put(headerOf(store, adding.result as number, record));
    await transactionDone(tx);
    return adding.result as number;
  }

  /** Rebuilds the in-memory view from the item headers: a few dozen bytes per item, so a cold start
   *  with hundreds of megabytes queued answers quickly (the items themselves are not read). */
  private async scan(): Promise<void> {
    await new Promise<void>((resolve, reject) => {
      const cursorRequest = this.db.transaction(HEADERS).objectStore(HEADERS).openCursor();
      cursorRequest.onerror = () => reject(cursorRequest.error);
      cursorRequest.onsuccess = () => {
        const cursor = cursorRequest.result;
        if (!cursor) return resolve();
        const h = cursor.value as HeaderRecord;
        this.track({ store: h.store, id: h.id, sid: h.sid, t: h.t, size: h.size, start: h.start, stream: h.stream, seq: h.seq, failingSince: h.failingSince });
        this.total += h.size;
        cursor.continue();
      };
    });
    const infos = (await request(this.db.transaction("lost").objectStore("lost").getAll())) as LostInfo[];
    for (const info of infos) {
      const expired = this.now() - info.since > LOST_FLAG_TTL_MS;
      const stale = expired && (info.startRejected === true || !this.pending.has(info.sid));
      if (stale) {
        const tx = this.db.transaction("lost", "readwrite");
        tx.objectStore("lost").delete(info.sid);
        await transactionDone(tx);
      } else {
        this.lost.set(info.sid, info);
      }
    }
  }
}
