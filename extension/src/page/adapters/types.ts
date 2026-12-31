/**
 * What a platform adapter (Meet in Task 14, others later) may do in the page. Adapters are the only
 * platform-specific code; the core owns the session, the recorders and the relay.
 */

import type { EndReason, MixedSpec, ProtocolEvent, StreamKind } from "../../shared/protocol";
import type { PageNoticeKind } from "../../shared/messages";
import type { AudioTap } from "../tap";

export interface SessionMeta {
  meeting_code: string;
  /** May be empty and set later with a `title` event. */
  title?: string;
  /** Default: the page's address. */
  url?: string;
}

export interface AdapterContext {
  /** Send a protocol event for the current session (dropped when there is none, or it was stopped). */
  emit(event: ProtocolEvent): void;
  /** Record `track` as stream `stream`; emits `stream_added` with the time audio really started to
   *  flow. Stream ids are unique per session: a name that was used once (even after `stopTrack`)
   *  is refused and logged, because a second recorder would restart at seq 0 and the daemon would
   *  drop its chunks as duplicates. Use a new name for a new recording. `mixed` (lanes only) says
   *  the lane is a mix of several people and how its activity signal behaves. */
  recordTrack(stream: string, kind: StreamKind, track: MediaStreamTrack, participant?: string, mixed?: MixedSpec): void;
  /** Stop that recorder (its last chunk is still sent) and emit `stream_removed`. */
  stopTrack(stream: string): void;
  /** The encoded-frame tap (`page/tap.ts`), null where the browser cannot use one: a receiver
   *  whose encoded audio the page takes is recorded from its decoded frames instead of its track. */
  audioTap?: AudioTap | null;
  /** Called for every `RTCPeerConnection` the page creates, after its constructor ran. */
  onPeerConnection(callback: (pc: RTCPeerConnection) => void): void;
  /** Epoch ms. */
  now(): number;
  /** The current session's id; it stays set after a «no» or a stop until `endSession`, so an
   *  adapter that checks `sessionId() === null` before `startSession` does not ask again. */
  sessionId(): string | null;
  /** Tells the popup something about this page (`PAGE_NOTICES`). Posted at once, whatever the session
   *  phase, even with no session; the relay keeps the last one for 30 minutes. */
  notice(kind: PageNoticeKind, code?: number): void;
  /** The user is in a call with its sound on, but none of that sound reaches the adapter (`true`), or
   *  that is over (`false`): the relay says «cannot record» on the page, in the badge and in the popup.
   *  Say it only on evidence: silence, a waiting room or sound not joined yet is not a failure.
   *  `meetingCode` lets the relay stay quiet about a call on the exclude list. */
  soundMissing(missing: boolean, meetingCode?: string): void;
  /** Starts a session (once; a second call returns the running one) and returns its id. */
  startSession(meta: SessionMeta): string;
  /** The call is over: finish the recorders, then send `session_end`. */
  endSession(reason: EndReason): void;
}

export interface Adapter {
  platform: string;
  matches(loc: Location): boolean;
  attach(ctx: AdapterContext): void;
  /** Called when the relay allows page capture (including its configured buffer) or stops it. */
  recordingStateChanged?(recording: boolean): void;
  /** True: the core installs the encoded-frame tap (`ctx.audioTap`) before the page script runs.
   *  Only for a platform whose page takes the receivers' encoded audio and leaves the tracks
   *  silent (Meet); the tap puts a stream between the page and its frames, so an adapter whose
   *  platform decrypts or transforms frames itself must not set it. */
  encodedTap?: boolean;
  /** Resolves once every platform payload received so far has been handled (some are decoded
   *  asynchronously, e.g. inflated). For tests and diagnostics; the core does not need it. */
  idle?(): Promise<void>;
}
