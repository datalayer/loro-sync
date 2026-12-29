/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A room: one Loro document and the presence of those editing it, kept in
 * sync with a server over one WebSocket of binary frames.
 *
 * What it costs: a local edit sends the bytes Loro produced for that edit
 * and nothing else; a reconnect sends a version vector and receives only
 * what was missed; nothing here walks or exports the whole document after
 * the first load.
 */

import { LoroDoc, VersionVector } from 'loro-crdt';
import { debugLog } from './debug';
import { type Kind, isKind, readMeta, writeMeta } from './kinds';
import { Presence, type PresenceUser, type SelectionByKind } from './presence';
import {
  CloseCode,
  MessageType,
  PING_FRAME,
  PONG_FRAME,
  PRESENCE_REQUEST_FRAME,
  type ProtocolError,
  decodeError,
  decodeFrame,
  decodeWelcome,
  isFatalCloseCode,
  isRenewableCloseCode,
  encodeFrame,
  roomUrl,
} from './protocol';

export type RoomStatus = 'connecting' | 'connected' | 'disconnected' | 'closed';

/**
 * A token, or what gives one. A string is sent at every connection, and a
 * refusal (4003) is final. A function is a token that can be renewed: it is
 * called before the first connection, its token is kept for the
 * reconnections, and it is called again, once, when the server closes with
 * 1008 or 4003; the room then retries at once, and a second refusal is final.
 */
export type TokenSource = string | (() => string | Promise<string>);

/** How a connection ended: the WebSocket close code and reason. */
export type RoomClose = { code: number; reason: string };

export type RoomError = ProtocolError & {
  /** True when the room stopped and will not reconnect. */
  fatal: boolean;
};

export type RoomEvents = {
  status: RoomStatus;
  synced: boolean;
  /** True from a local edit until the server confirmed it has every local edit made so far. */
  pending: boolean;
  readOnly: boolean;
  error: RoomError;
};

export type RoomStats = {
  framesSent: number;
  bytesSent: number;
  framesReceived: number;
  bytesReceived: number;
  snapshotsReceived: number;
  updatesReceived: number;
  updatesSent: number;
  connections: number;
};

/** The part of a WebSocket the room uses. */
export type WebSocketLike = {
  binaryType: string;
  readyState: number;
  onopen: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null;
  onerror: ((event: unknown) => void) | null;
  send(data: Uint8Array): void;
  close(code?: number, reason?: string): void;
};

export type JoinRoomOptions<K extends Kind = Kind> = {
  /** The server's base URL: the room is at `<url>/<kind>/<id>`. */
  url: string;
  kind: K;
  id: string;
  /** Sent as `?token=`. A function is asked for a token when one is needed: see `TokenSource`. */
  token?: TokenSource;
  /** Who the local peer is, for presence. */
  user: PresenceUser;
  /** A document to sync instead of a new one, for example one loaded from a local cache. */
  doc?: LoroDoc;
  /** What the host already knows of its access. The server's WELCOME has the last word. */
  readOnly?: boolean;
  /**
   * Fill a room nobody seeded yet. Called at most once per sync, after the
   * server said it holds nothing of this kind (no `meta` map) and only when
   * this connection may write; the room then writes `meta` in the same
   * commit. Two peers joining the same empty room in the same instant may
   * both be called: write under fixed root names and keys, so two seeds
   * merge into one.
   */
  seed?: (doc: LoroDoc) => void;
  /** Connect at once. Default true; with false, call `connect()`. */
  connect?: boolean;
  /** When local updates leave: at the end of the current task (default) or at the next frame. */
  flush?: 'microtask' | 'frame';
  /** Also sync with the other tabs of this browser through a BroadcastChannel. Default false. */
  crossTab?: boolean;
  /** The least time between two presence publications, ms. Default 50. */
  presenceThrottleMs?: number;
  /** A peer silent for this long is gone, ms. Default 30 000. */
  presenceTimeoutMs?: number;
  /** How often the connection is checked with a PING, ms. Default 25 000. */
  pingIntervalMs?: number;
  /** The first reconnection delay, doubled at each failure, ms. Default 250. */
  reconnectMinMs?: number;
  /** The longest reconnection delay, ms. Default 10 000. */
  reconnectMaxMs?: number;
  /** The WebSocket constructor, when the global one is not wanted. */
  WebSocket?: new (url: string) => WebSocketLike;
};

export interface Room<K extends Kind = Kind> {
  readonly kind: K;
  readonly id: string;
  readonly doc: LoroDoc;
  /** The local peer id, as a decimal string: the key of its presence. */
  readonly peerId: string;
  readonly presence: Presence<SelectionByKind[K]>;
  readonly status: RoomStatus;
  /** True once the room holds what the server holds, and the server what the room holds. */
  readonly synced: boolean;
  /**
   * True from a local edit until the server confirmed it holds every local
   * edit made so far: what an editor shows as unsaved. The confirmation is
   * the server's answer to a PING sent after the edits, on the same
   * connection (one in flight at a time). False on a read-only connection,
   * whose edits never leave.
   */
  readonly pending: boolean;
  /** True when the server refuses this connection's updates: editors disable editing. */
  readonly readOnly: boolean;
  /**
   * How the last connection ended, null while none did: why the room is
   * reconnecting (1012 a restart, 4009 open elsewhere...) or why it stopped
   * (4003 refused).
   */
  readonly lastClose: RoomClose | null;
  readonly stats: Readonly<RoomStats>;
  on<E extends keyof RoomEvents>(event: E, listener: (value: RoomEvents[E]) => void): () => void;
  /** Resolves at the next `synced`, at once when already synced; rejects when the room stops first. */
  whenSynced(): Promise<void>;
  /** Open the connection again after `disconnect()`. */
  connect(): void;
  /** Drop the connection and stay offline. Local edits are kept and sent at the next `connect()`. */
  disconnect(): void;
  /** Leave for good: presence withdrawn, connection closed, nothing left subscribed. */
  close(): void;
}

const WS_OPEN = 1;

/** The origin of the commit that writes a room's `meta`. Undo managers exclude the `sync-` prefix. */
export const META_ORIGIN = 'sync-meta';

function unrefTimer(timer: unknown): void {
  const candidate = timer as { unref?: () => void };
  if (candidate && typeof candidate.unref === 'function') {
    candidate.unref();
  }
}

function toBytes(data: unknown): Uint8Array | null {
  if (data instanceof Uint8Array) {
    return data;
  }
  if (data instanceof ArrayBuffer) {
    return new Uint8Array(data);
  }
  if (ArrayBuffer.isView(data)) {
    return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  }
  return null;
}

class RoomImpl<K extends Kind> implements Room<K> {
  readonly kind: K;
  readonly id: string;
  readonly doc: LoroDoc;
  readonly peerId: string;
  readonly presence: Presence<SelectionByKind[K]>;
  readonly stats: RoomStats = {
    framesSent: 0,
    bytesSent: 0,
    framesReceived: 0,
    bytesReceived: 0,
    snapshotsReceived: 0,
    updatesReceived: 0,
    updatesSent: 0,
    connections: 0,
  };

  private _status: RoomStatus = 'disconnected';
  private _synced = false;
  private _pending = false;
  private _readOnly: boolean;
  private _lastClose: RoomClose | null = null;

  /** The token in use, when `options.token` is a function. */
  private token: string | undefined;
  /** Whether the function is to be asked before the next connection. */
  private askToken = true;
  /** Whether it was already asked again since the last sync. */
  private tokenRenewed = false;

  private readonly options: JoinRoomOptions<K>;
  private socket: WebSocketLike | null = null;
  /** Counts connection attempts: a callback of an older attempt does nothing. */
  private generation = 0;
  private wanted = false;
  private failures = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private lastMessageAt = 0;

  /** Local update blobs not sent yet. */
  private unsent: Uint8Array[] = [];
  private flushScheduled = false;
  /** The version at the last flush or import: where an export of several local commits starts. */
  private sentVersion: VersionVector | null = null;
  /** The number of the last confirmation asked for (a PING carrying it), 0 for none. */
  private ackSeq = 0;
  /** The confirmation awaited, null when none is. */
  private ackInFlight: number | null = null;
  /** Local edits went out after the confirmation awaited was asked for: ask again when it comes. */
  private ackAgain = false;
  /** Updates received and not imported yet: a burst is imported in one pass. */
  private incoming: Uint8Array[] = [];
  private importScheduled = false;

  private channel: BroadcastChannel | null = null;
  private listeners: { [E in keyof RoomEvents]: Set<(value: RoomEvents[E]) => void> } = {
    status: new Set(),
    synced: new Set(),
    pending: new Set(),
    readOnly: new Set(),
    error: new Set(),
  };
  private cleanups: Array<() => void> = [];

  constructor(options: JoinRoomOptions<K>) {
    if (!isKind(options.kind)) {
      throw new Error(`loro-sync: unknown kind "${String(options.kind)}"`);
    }
    if (!options.id) {
      throw new Error('loro-sync: a room needs an id');
    }
    this.options = options;
    this.kind = options.kind;
    this.id = options.id;
    this.doc = options.doc ?? new LoroDoc();
    this.peerId = this.doc.peerIdStr;
    this._readOnly = options.readOnly === true;
    this.presence = new Presence<SelectionByKind[K]>({
      peerId: this.peerId,
      user: options.user,
      kind: options.kind,
      throttleMs: options.presenceThrottleMs,
      timeoutMs: options.presenceTimeoutMs,
    });

    // The bytes of each local commit, as Loro hands them: never an export of the document.
    this.cleanups.push(
      this.doc.subscribeLocalUpdates((bytes) => {
        if (!this._readOnly) {
          this.setPending(true);
        }
        if (!this._synced && !this.channel) {
          // Not synced: the handshake sends what the server lacks in one go.
          return;
        }
        this.unsent.push(bytes);
        this.scheduleFlush();
      }),
    );
    this.cleanups.push(
      this.presence.onLocalUpdate((bytes) => {
        const frame = encodeFrame(MessageType.PRESENCE, bytes);
        this.send(frame);
        this.channel?.postMessage(frame);
      }),
    );

    if (options.crossTab && typeof BroadcastChannel !== 'undefined') {
      this.openChannel();
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      const online = () => {
        if (this.wanted && this._status === 'disconnected') {
          this.failures = 0;
          this.open();
        }
      };
      window.addEventListener('online', online);
      this.cleanups.push(() => window.removeEventListener('online', online));
    }
    if (options.connect !== false) {
      this.connect();
    }
  }

  get status(): RoomStatus {
    return this._status;
  }

  get synced(): boolean {
    return this._synced;
  }

  get pending(): boolean {
    return this._pending;
  }

  get readOnly(): boolean {
    return this._readOnly;
  }

  get lastClose(): RoomClose | null {
    return this._lastClose;
  }

  on<E extends keyof RoomEvents>(event: E, listener: (value: RoomEvents[E]) => void): () => void {
    const set = this.listeners[event] as Set<(value: RoomEvents[E]) => void>;
    set.add(listener);
    return () => {
      set.delete(listener);
    };
  }

  whenSynced(): Promise<void> {
    if (this._synced) {
      return Promise.resolve();
    }
    if (this._status === 'closed') {
      return Promise.reject(new Error('loro-sync: the room is closed'));
    }
    return new Promise<void>((resolve, reject) => {
      const offs: Array<() => void> = [];
      const done = (settle: () => void) => {
        offs.forEach((off) => off());
        settle();
      };
      offs.push(
        this.on('synced', (synced) => {
          if (synced) {
            done(resolve);
          }
        }),
        this.on('status', (status) => {
          if (status === 'closed') {
            done(() => reject(new Error('loro-sync: the room closed before it synced')));
          }
        }),
      );
    });
  }

  connect(): void {
    if (this._status === 'closed' || this.wanted) {
      return;
    }
    this.wanted = true;
    this.failures = 0;
    this.open();
  }

  disconnect(): void {
    if (this._status === 'closed') {
      return;
    }
    this.wanted = false;
    this.dropSocket(true);
    this.setSynced(false);
    this.setStatus('disconnected');
  }

  close(): void {
    if (this._status === 'closed') {
      return;
    }
    this.wanted = false;
    // Withdraw presence while the socket can still carry it.
    this.presence.leave();
    this.dropSocket(true);
    this.setSynced(false);
    this.setStatus('closed');
    this.cleanups.forEach((cleanup) => cleanup());
    this.cleanups = [];
    this.presence.destroy();
    if (this.channel) {
      this.channel.close();
      this.channel = null;
    }
    this.unsent = [];
    (Object.keys(this.listeners) as Array<keyof RoomEvents>).forEach((event) => {
      this.listeners[event].clear();
    });
  }

  /* Connection */

  private async open(): Promise<void> {
    this.clearReconnect();
    this.dropSocket(false);
    const generation = ++this.generation;
    this.setStatus('connecting');

    let token: string | undefined;
    try {
      const source = this.options.token;
      if (typeof source === 'function') {
        if (this.askToken) {
          const fresh = await source();
          if (generation !== this.generation || !this.wanted) {
            return;
          }
          this.token = fresh;
          this.askToken = false;
        }
        token = this.token;
      } else {
        token = source;
      }
    } catch (error) {
      if (generation !== this.generation || !this.wanted) {
        return;
      }
      debugLog('[loro-sync] token renewal failed', error);
      this.setStatus('disconnected');
      this.scheduleReconnect();
      return;
    }
    if (generation !== this.generation || !this.wanted) {
      return;
    }

    const Socket = this.options.WebSocket ?? (globalThis as { WebSocket?: new (url: string) => WebSocketLike }).WebSocket;
    if (!Socket) {
      this.fail({ code: 'invalid', message: 'No WebSocket implementation is available.' });
      return;
    }
    let socket: WebSocketLike;
    try {
      socket = new Socket(roomUrl(this.options.url, this.kind, this.id, token));
    } catch (error) {
      this.fail({ code: 'invalid', message: String((error as Error)?.message ?? error) });
      return;
    }
    socket.binaryType = 'arraybuffer';
    this.socket = socket;
    this.stats.connections++;

    socket.onopen = () => {
      if (generation !== this.generation) {
        return;
      }
      this.lastMessageAt = Date.now();
      this.setStatus('connected');
      this.startPing();
      // What we have, as a version vector: the server answers with what we miss.
      const version = this.doc.oplogVersion();
      this.send(
        encodeFrame(MessageType.SYNC_REQUEST, version.length() === 0 ? undefined : version.encode()),
      );
      this.send(PRESENCE_REQUEST_FRAME);
      const presence = this.presence.encodeLocal();
      if (presence) {
        this.send(encodeFrame(MessageType.PRESENCE, presence));
      }
    };
    socket.onmessage = (event) => {
      if (generation !== this.generation) {
        return;
      }
      const bytes = toBytes(event.data);
      if (!bytes || bytes.length === 0) {
        // The protocol has no text frames.
        return;
      }
      this.lastMessageAt = Date.now();
      this.stats.framesReceived++;
      this.stats.bytesReceived += bytes.length;
      this.receive(bytes);
    };
    socket.onerror = () => {
      // A close event follows; the reconnection is decided there.
    };
    socket.onclose = (event) => {
      if (generation !== this.generation) {
        return;
      }
      this.socket = null;
      this.stopPing();
      this.ackInFlight = null;
      this.ackAgain = false;
      this.setSynced(false);
      this.presence.reset();
      const code = event?.code;
      if (typeof code === 'number') {
        this._lastClose = { code, reason: event?.reason ?? '' };
      }
      if (code === CloseCode.UNKNOWN_KIND) {
        this.fail({ code: 'kind_mismatch', message: `The server does not know the kind "${this.kind}".` });
        return;
      }
      if (isRenewableCloseCode(code) && typeof this.options.token === 'function') {
        if (this.tokenRenewed) {
          // The token asked for after a refusal is refused too.
          this.fail({ code: 'refused', message: event?.reason || 'The server refused the connection.' });
          return;
        }
        // The token expired or was revoked: once, at once, with a new one.
        this.tokenRenewed = true;
        this.askToken = true;
        this.setStatus('disconnected');
        if (this.wanted) {
          this.open();
        }
        return;
      }
      if (isFatalCloseCode(code)) {
        this.fail({
          code: code === CloseCode.NO_TOKEN ? 'no_token' : 'refused',
          message: event?.reason || 'The server refused the connection.',
        });
        return;
      }
      if (code === CloseCode.OPEN_ELSEWHERE) {
        // Not final: the room is joined once the other one empties.
        this.emit('error', {
          code: 'open_elsewhere',
          message: event?.reason || 'The room is open elsewhere.',
          fatal: false,
        });
      }
      // Anything else reconnects: a lost network, a server shutdown (1001),
      // a room evicted or restarting (1012), a connection too slow (1013),
      // a room open elsewhere (4009), an expired token given as a string (1008).
      this.setStatus('disconnected');
      if (this.wanted) {
        this.scheduleReconnect();
      }
    };
  }

  private receive(bytes: Uint8Array): void {
    const { type, payload } = decodeFrame(bytes);
    if (type !== MessageType.SYNC_SNAPSHOT && type !== MessageType.UPDATE) {
      // In the order received: what follows may rely on the document.
      this.importIncoming();
    }
    switch (type) {
      case MessageType.SYNC_SNAPSHOT:
        this.stats.snapshotsReceived++;
        this.importRemote(payload);
        break;
      case MessageType.UPDATE:
        this.stats.updatesReceived++;
        this.importRemote(payload);
        break;
      case MessageType.SYNC_DONE:
        this.finishSync(payload);
        break;
      case MessageType.PRESENCE:
        try {
          this.presence.apply(payload);
        } catch (error) {
          debugLog('[loro-sync] presence refused', error);
        }
        break;
      case MessageType.PING:
        this.send(payload.length === 0 ? PONG_FRAME : encodeFrame(MessageType.PONG, payload));
        break;
      case MessageType.PONG:
        this.receiveAck(payload);
        break;
      case MessageType.ERROR:
        this.receiveError(payload);
        break;
      case MessageType.WELCOME:
        this.receiveWelcome(payload);
        break;
      default:
        debugLog('[loro-sync] unknown frame type', type);
    }
  }

  /**
   * Take an update from the server or another tab. It is imported in a task
   * of its own, with the others that arrive before it runs: a burst from
   * many peers costs one pass over the document, not one per update.
   */
  private importRemote(payload: Uint8Array): void {
    this.incoming.push(payload);
    if (this.importScheduled) {
      return;
    }
    this.importScheduled = true;
    defer(() => {
      this.importScheduled = false;
      this.importIncoming();
    });
  }

  private importIncoming(): void {
    const incoming = this.incoming;
    if (incoming.length === 0) {
      return;
    }
    this.incoming = [];
    // What is waiting goes out first, so the next export starts after this import.
    this.flush();
    try {
      let status;
      if (incoming.length === 1) {
        status = this.doc.import(incoming[0]);
      } else {
        status = this.doc.importBatch(incoming);
        // What the merge of a burst needed is not kept until the next one.
        this.doc.freeDiffCalculator();
      }
      this.sentVersion = this.doc.oplogVersion();
      if (status && status.pending && this.socket) {
        // An update whose predecessors never came: ask for what is missing.
        this.send(encodeFrame(MessageType.SYNC_REQUEST, this.doc.oplogVersion().encode()));
      }
    } catch (error) {
      this.emit('error', {
        code: 'invalid',
        message: `An update could not be imported: ${String((error as Error)?.message ?? error)}`,
        fatal: false,
      });
    }
  }

  private finishSync(payload: Uint8Array): void {
    this.flush();
    const meta = readMeta(this.doc);
    if (meta && meta.kind !== this.kind) {
      this.fail({
        code: 'kind_mismatch',
        message: `The room is a ${meta.kind}, not a ${this.kind}.`,
      });
      return;
    }
    if (!this._readOnly) {
      let serverVersion: VersionVector | null = null;
      try {
        serverVersion = payload.length > 0 ? VersionVector.decode(payload) : null;
      } catch (error) {
        debugLog('[loro-sync] unreadable server version', error);
      }
      const local = this.doc.oplogVersion();
      const order = serverVersion ? local.compare(serverVersion) : local.length() === 0 ? 0 : 1;
      // Ahead of the server, or concurrent with it: send exactly what it lacks.
      if (order === undefined || order > 0) {
        const update = serverVersion
          ? this.doc.export({ mode: 'update', from: serverVersion })
          : this.doc.export({ mode: 'update' });
        this.stats.updatesSent++;
        this.send(encodeFrame(MessageType.UPDATE, update));
        if (this._pending) {
          this.requestAck();
        }
      } else if (this._pending && this.ackInFlight === null) {
        // The server already holds every local edit.
        this.setPending(false);
      }
    }
    this.unsent = [];
    this.sentVersion = this.doc.oplogVersion();
    this.failures = 0;
    this.tokenRenewed = false;
    this.setSynced(true);
    // A room nobody seeded (a deck, a spreadsheet: their clients own the
    // schema) is told its kind by the first peer that may write.
    if (!meta && !this._readOnly) {
      this.options.seed?.(this.doc);
      writeMeta(this.doc, this.kind);
      this.doc.commit({ origin: META_ORIGIN });
    }
  }

  private receiveError(payload: Uint8Array): void {
    let error: ProtocolError;
    try {
      error = decodeError(payload);
    } catch {
      error = { code: 'invalid', message: 'The server sent an unreadable error.' };
    }
    if (error.code === 'read_only') {
      this.setReadOnly(true);
      this.emit('error', { ...error, fatal: false });
      return;
    }
    if (error.code === 'kind_mismatch') {
      this.fail(error);
      return;
    }
    this.emit('error', { ...error, fatal: false });
  }

  /** What this connection may do, said first and again when it changes. */
  private receiveWelcome(payload: Uint8Array): void {
    let welcome;
    try {
      welcome = decodeWelcome(payload);
    } catch {
      this.emit('error', { code: 'invalid', message: 'The server sent an unreadable welcome.', fatal: false });
      return;
    }
    if (welcome.kind !== this.kind) {
      this.fail({ code: 'kind_mismatch', message: `The room is a ${welcome.kind}, not a ${this.kind}.` });
      return;
    }
    this.setReadOnly(welcome.access !== 'update');
  }

  /** Stop for good, saying why. */
  private fail(error: ProtocolError): void {
    this.wanted = false;
    this.dropSocket(true);
    this.setSynced(false);
    this.emit('error', { ...error, fatal: true });
    this.setStatus('closed');
    // A room that failed is closed for good: its presence goes with it.
    this.presence.destroy();
  }

  private dropSocket(resetPresence: boolean): void {
    this.clearReconnect();
    this.stopPing();
    this.ackInFlight = null;
    this.ackAgain = false;
    const socket = this.socket;
    if (socket) {
      this.socket = null;
      // Its events are not ours any more: a new attempt may already be on its way.
      this.generation++;
      socket.onopen = null;
      socket.onmessage = null;
      socket.onclose = null;
      socket.onerror = null;
      try {
        socket.close(1000);
      } catch {
        // Already closed.
      }
      if (resetPresence) {
        this.presence.reset();
      }
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null || !this.wanted) {
      return;
    }
    const min = this.options.reconnectMinMs ?? 250;
    const max = this.options.reconnectMaxMs ?? 10_000;
    const delay = Math.min(max, min * 2 ** this.failures) * (0.75 + Math.random() * 0.5);
    this.failures++;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.wanted) {
        this.open();
      }
    }, delay);
    unrefTimer(this.reconnectTimer);
  }

  private clearReconnect(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private startPing(): void {
    this.stopPing();
    const interval = this.options.pingIntervalMs ?? 25_000;
    this.pingTimer = setInterval(() => {
      if (!this.socket) {
        return;
      }
      if (Date.now() - this.lastMessageAt > interval * 2) {
        // Silent for two intervals, though each PING asks for an answer: the
        // socket is dead without having closed. Open another without waiting for it.
        debugLog('[loro-sync] silent connection, reconnecting');
        this.dropSocket(false);
        this.setSynced(false);
        this.presence.reset();
        this.setStatus('disconnected');
        if (this.wanted) {
          this.open();
        }
        return;
      }
      this.send(PING_FRAME);
    }, interval);
    unrefTimer(this.pingTimer);
  }

  private stopPing(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  /* Local updates */

  private scheduleFlush(): void {
    if (this.flushScheduled) {
      return;
    }
    this.flushScheduled = true;
    const run = () => {
      this.flushScheduled = false;
      this.flush();
    };
    if (
      this.options.flush === 'frame' &&
      typeof requestAnimationFrame === 'function' &&
      !(typeof document !== 'undefined' && document.hidden)
    ) {
      // A hidden tab gets no frames: it flushes at the end of the task instead.
      requestAnimationFrame(run);
    } else {
      queueMicrotask(run);
    }
  }

  /**
   * Send what local edits produced since the last flush. One commit is one
   * blob, sent as Loro made it. Several commits in the same task or frame are
   * exported once, from the version before the first of them, as one frame.
   */
  private flush(): void {
    const pending = this.unsent;
    if (pending.length === 0) {
      return;
    }
    this.unsent = [];
    const from = this.sentVersion;
    this.sentVersion = this.doc.oplogVersion();
    if (this._readOnly) {
      return;
    }
    const updates =
      pending.length > 1 && from ? [this.doc.export({ mode: 'update', from })] : pending;
    for (const update of updates) {
      const frame = encodeFrame(MessageType.UPDATE, update);
      if (this._synced) {
        this.stats.updatesSent++;
        this.send(frame);
      }
      this.channel?.postMessage(frame);
    }
    if (this._synced && this._pending) {
      this.requestAck();
    }
  }

  /* Confirmation of local edits */

  /**
   * Ask the server to confirm it holds what this connection sent: a PING
   * carrying a number, answered in order with a PONG carrying it back. One
   * is in flight at a time; edits sent meanwhile ask again when it comes.
   */
  private requestAck(): void {
    const socket = this.socket;
    if (!socket || socket.readyState !== WS_OPEN) {
      return;
    }
    if (this.ackInFlight !== null) {
      this.ackAgain = true;
      return;
    }
    this.ackSeq = (this.ackSeq % 0xffffffff) + 1;
    this.ackInFlight = this.ackSeq;
    const payload = new Uint8Array(4);
    new DataView(payload.buffer).setUint32(0, this.ackSeq);
    this.send(encodeFrame(MessageType.PING, payload));
  }

  private receiveAck(payload: Uint8Array): void {
    if (payload.length !== 4 || this.ackInFlight === null) {
      return;
    }
    const seq = new DataView(payload.buffer, payload.byteOffset, 4).getUint32(0);
    if (seq !== this.ackInFlight) {
      return;
    }
    this.ackInFlight = null;
    if (this.ackAgain) {
      this.ackAgain = false;
      this.requestAck();
      return;
    }
    if (this.unsent.length === 0 && !this.flushScheduled) {
      this.setPending(false);
    }
  }

  private send(frame: Uint8Array): void {
    const socket = this.socket;
    if (!socket || socket.readyState !== WS_OPEN) {
      return;
    }
    try {
      socket.send(frame);
      this.stats.framesSent++;
      this.stats.bytesSent += frame.length;
    } catch (error) {
      debugLog('[loro-sync] send failed', error);
    }
  }

  /* Other tabs */

  private openChannel(): void {
    const channel = new BroadcastChannel(`loro-sync/${this.kind}/${this.id}`);
    this.channel = channel;
    channel.onmessage = (event: MessageEvent) => {
      const bytes = toBytes(event.data);
      if (!bytes || bytes.length === 0) {
        return;
      }
      const { type, payload } = decodeFrame(bytes);
      if (type === MessageType.UPDATE) {
        this.importRemote(payload);
      } else if (type === MessageType.PRESENCE) {
        try {
          this.presence.apply(payload);
        } catch (error) {
          debugLog('[loro-sync] presence refused', error);
        }
      } else if (type === MessageType.SYNC_REQUEST) {
        // Another tab opened: give it what it lacks, if we have more.
        try {
          const theirs = payload.length > 0 ? VersionVector.decode(payload) : null;
          const ours = this.doc.oplogVersion();
          const order = theirs ? ours.compare(theirs) : ours.length() === 0 ? 0 : 1;
          if (order === undefined || order > 0) {
            const update = theirs
              ? this.doc.export({ mode: 'update', from: theirs })
              : this.doc.export({ mode: 'update' });
            channel.postMessage(encodeFrame(MessageType.UPDATE, update));
          }
          const presence = this.presence.encodeLocal();
          if (presence) {
            channel.postMessage(encodeFrame(MessageType.PRESENCE, presence));
          }
        } catch (error) {
          debugLog('[loro-sync] cross-tab sync failed', error);
        }
      }
    };
    const version = this.doc.oplogVersion();
    channel.postMessage(
      encodeFrame(MessageType.SYNC_REQUEST, version.length() === 0 ? undefined : version.encode()),
    );
  }

  /* State */

  private setStatus(status: RoomStatus): void {
    if (this._status !== status) {
      this._status = status;
      this.emit('status', status);
    }
  }

  private setSynced(synced: boolean): void {
    if (this._synced !== synced) {
      this._synced = synced;
      this.emit('synced', synced);
    }
  }

  private setPending(pending: boolean): void {
    if (this._pending !== pending) {
      this._pending = pending;
      this.emit('pending', pending);
    }
  }

  private setReadOnly(readOnly: boolean): void {
    if (this._readOnly !== readOnly) {
      this._readOnly = readOnly;
      this.emit('readOnly', readOnly);
    }
    if (readOnly) {
      // Its edits never leave: nothing is waiting for the server.
      this.setPending(false);
    }
  }

  private emit<E extends keyof RoomEvents>(event: E, value: RoomEvents[E]): void {
    for (const listener of Array.from(this.listeners[event])) {
      (listener as (value: RoomEvents[E]) => void)(value);
    }
  }
}

/**
 * Run in a task of its own, soon. A message channel is not slowed down in a
 * hidden tab, as a timer is.
 */
function defer(run: () => void): void {
  if (typeof MessageChannel === 'function') {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => {
      channel.port1.close();
      run();
    };
    channel.port2.postMessage(null);
  } else {
    setTimeout(run, 0);
  }
}

/**
 * Join a room. The room connects at once, reconnects by itself, and is
 * `synced` once it and the server hold the same document.
 */
export function joinRoom<K extends Kind>(options: JoinRoomOptions<K>): Room<K> {
  return new RoomImpl(options);
}
