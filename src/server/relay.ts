/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A relay for development and tests (Node): rooms of any kind, kept in
 * memory, speaking the binary protocol. The production server is the Python
 * package; this one follows the same contract so a client cannot tell.
 *
 * Like it, the relay imports the updates that arrive in one turn of the event
 * loop in one pass, and joins the heads of a room that many peers edit at
 * once (`joinHeads`).
 */

import http from 'node:http';
import type { IncomingMessage } from 'node:http';
import { EphemeralStore, LoroDoc, VersionVector } from 'loro-crdt';
import { WebSocketServer, type WebSocket } from 'ws';
import { JOIN_ORIGIN, META_CONTAINER, META_JOIN, type Kind, isKind, readMeta, writeMeta } from '../core/kinds';
import { initNotebook } from '@datalayer/nbmodel';
import {
  CloseCode,
  MessageType,
  PONG_FRAME,
  decodeFrame,
  encodeError,
  encodeFrame,
  encodeWelcome,
  isEmptyVersion,
  parseRoomPath,
} from '../core/protocol';

export type RelayAccess = { readOnly?: boolean };

/**
 * Thrown by `authorize` to refuse a connection with a close code and reason
 * of its choice: 4009 while the room is open elsewhere, which clients retry.
 * Returning false closes with 4003.
 */
export class ConnectionRefused extends Error {
  readonly code: number;
  readonly reason: string;

  constructor(code: number, reason: string) {
    super(`${code} ${reason}`);
    this.code = code;
    this.reason = reason;
  }
}

export type RelayAuthorize = (request: {
  kind: Kind;
  id: string;
  token: string | null;
  request: IncomingMessage;
}) => RelayAccess | false | Promise<RelayAccess | false>;

export type RelayOptions = {
  /** Refuse a connection without `?token=` (close 4001). Default false. */
  requireToken?: boolean;
  /** Decide who may join, and whether read-only. Default: everyone, read-write. */
  authorize?: RelayAuthorize;
  /**
   * What a new room holds, after the relay's own seed: `meta` for a document
   * and a notebook, and an empty notebook root. A deck and a spreadsheet
   * start empty: their clients own the schema and seed the room, `meta` included.
   */
  seed?: (doc: LoroDoc, kind: Kind, id: string) => void;
  /** A peer silent for this long is dropped from presence, ms. Default 30 000. */
  presenceTimeoutMs?: number;
  /** How often each connection is checked, ms. Default 30 000. */
  pingIntervalMs?: number;
  /**
   * A room whose history has more concurrent heads than this is joined by a
   * change of the relay's (`meta.join`), so that updates stay small however
   * many peers edit at once. 0 never joins. Default 8.
   */
  joinHeads?: number;
};

type Connection = { readOnly: boolean; presenceKeys: Set<string>; alive: boolean };

/** An UPDATE frame received and not imported yet. */
type Incoming = { socket: WebSocket; frame: Uint8Array; payload: Uint8Array };

const JOIN_HEADS = 8;

export class RelayRoom {
  readonly kind: Kind;
  readonly id: string;
  readonly presence: EphemeralStore;
  readonly connections = new Map<WebSocket, Connection>();
  /** Called when an update says the room is of another kind: the relay drops the room. */
  onKindMismatch: (() => void) | null = null;
  private readonly _doc: LoroDoc;
  private readonly joinHeads: number;
  /** The snapshot sent to a client that has nothing, kept until the document changes. */
  private snapshot: Uint8Array | null = null;
  /** Updates received in this turn of the event loop: imported together. */
  private incoming: Incoming[] = [];
  private drainScheduled = false;
  /** What waits for the updates received so far to be imported. */
  private afterDrain: Array<() => void> = [];
  private kindConfirmed = false;

  constructor(kind: Kind, id: string, options: RelayOptions) {
    this.kind = kind;
    this.id = id;
    this.joinHeads = options.joinHeads ?? JOIN_HEADS;
    const doc = new LoroDoc();
    this._doc = doc;
    if (kind === 'document' || kind === 'notebook') {
      writeMeta(doc, kind);
    }
    if (kind === 'notebook') {
      initNotebook(doc);
    }
    options.seed?.(doc, kind, id);
    doc.commit();
    // What the relay itself commits (the join of the heads) goes to everyone.
    doc.subscribeLocalUpdates((bytes) => {
      this.snapshot = null;
      this.broadcast(encodeFrame(MessageType.UPDATE, bytes), null);
    });
    this.presence = new EphemeralStore(options.presenceTimeoutMs ?? 30_000);
    // What the relay itself changes in presence (a peer that left) goes to everyone.
    this.presence.subscribeLocalUpdates((bytes) => {
      this.broadcast(encodeFrame(MessageType.PRESENCE, bytes), null);
    });
  }

  /** The room's document, with every update received so far. */
  get doc(): LoroDoc {
    if (this.incoming.length > 0) {
      this.drain();
    }
    return this._doc;
  }

  snapshotBytes(): Uint8Array {
    // With what was received: that drops a snapshot kept from before.
    const doc = this.doc;
    if (!this.snapshot) {
      this.snapshot = doc.export({ mode: 'snapshot' });
    }
    return this.snapshot;
  }

  /** Queue an UPDATE frame: imported with the others of this turn of the event loop. */
  receiveUpdate(socket: WebSocket, frame: Uint8Array, payload: Uint8Array): void {
    this.incoming.push({ socket, frame, payload });
    if (!this.confirmed()) {
      // Its kind is checked before anything else is taken.
      this.drain();
    } else if (!this.drainScheduled) {
      this.drainScheduled = true;
      setImmediate(() => {
        this.drainScheduled = false;
        this.drain();
      });
    }
  }

  /**
   * Run once the updates received so far are imported: at once when none
   * waits, else after the drain they wait for (a burst stays one import).
   */
  afterImport(run: () => void): void {
    if (this.incoming.length === 0) {
      run();
    } else {
      this.afterDrain.push(run);
    }
  }

  /** Import the queued updates in one pass and relay their frames, as they came. */
  private drain(): void {
    const after = this.afterDrain;
    this.afterDrain = [];
    try {
      this.importIncoming();
    } finally {
      for (const run of after) {
        run();
      }
    }
  }

  private importIncoming(): void {
    const incoming = this.incoming;
    if (incoming.length === 0) {
      return;
    }
    this.incoming = [];
    if (this.destroyed) {
      return;
    }
    let accepted = incoming;
    if (incoming.length > 1 && this.confirmed()) {
      try {
        this._doc.importBatch(incoming.map((item) => item.payload));
        // What the merge of a burst needed is not kept until the next one.
        this._doc.freeDiffCalculator();
      } catch {
        // One of them does not import: one by one says which. Those the
        // batch took are imported again, which changes nothing.
        accepted = this.importEach(incoming);
      }
    } else {
      accepted = this.importEach(incoming);
    }
    if (accepted.length === 0) {
      return;
    }
    this.snapshot = null;
    for (const item of accepted) {
      this.broadcast(item.frame, item.socket);
    }
    this.join();
  }

  private importEach(incoming: Incoming[]): Incoming[] {
    const accepted: Incoming[] = [];
    for (const item of incoming) {
      try {
        this._doc.import(item.payload);
      } catch (error) {
        item.socket.send(encodeError({ code: 'invalid', message: `Unreadable update: ${messageOf(error)}` }));
        continue;
      }
      // A room its clients seed says its kind with the first update: it must be the room's.
      const meta = this.kindConfirmed ? null : readMeta(this._doc);
      if (meta && meta.kind !== this.kind) {
        item.socket.send(
          encodeError({
            code: 'kind_mismatch',
            message: `Room ${this.id} is a ${this.kind}, not a ${meta.kind}.`,
          }),
        );
        // The update is already in the document: the room is dropped, nothing of it is relayed.
        this.onKindMismatch?.();
        return [];
      }
      accepted.push(item);
    }
    return accepted;
  }

  private confirmed(): boolean {
    if (!this.kindConfirmed) {
      this.kindConfirmed = readMeta(this._doc)?.kind === this.kind;
    }
    return this.kindConfirmed;
  }

  /**
   * Write the change that follows every head, when there are too many. A
   * peer's next edit names the heads it knows as its predecessors: with N
   * peers editing at once that is N of them in every update. After this
   * change it is one.
   */
  private join(): void {
    if (!this.joinHeads || !this.confirmed() || this._doc.oplogFrontiers().length <= this.joinHeads) {
      return;
    }
    const meta = this._doc.getMap(META_CONTAINER);
    const count = meta.get(META_JOIN);
    // A new value each time: writing the same one again makes no change.
    meta.set(META_JOIN, typeof count === 'number' ? count + 1 : 1);
    this._doc.commit({ origin: JOIN_ORIGIN });
  }

  broadcast(frame: Uint8Array, except: WebSocket | null): void {
    for (const socket of this.connections.keys()) {
      if (socket !== except && socket.readyState === socket.OPEN) {
        socket.send(frame);
      }
    }
  }

  /** True once the room was dropped: its presence store refuses any use from then on. */
  destroyed = false;

  destroy(): void {
    if (this.destroyed) {
      return;
    }
    this.destroyed = true;
    this.presence.destroy();
  }
}

export class Relay {
  /** The rooms by `<kind>/<id>`. */
  readonly rooms = new Map<string, RelayRoom>();
  private readonly options: RelayOptions;

  constructor(options: RelayOptions = {}) {
    this.options = options;
  }

  /** The room of a kind and id, when it exists. */
  getRoom(kind: Kind, id: string): RelayRoom | undefined {
    return this.rooms.get(`${kind}/${id}`);
  }

  /** The room of a kind and id, created when it does not exist. */
  room(kind: Kind, id: string): RelayRoom {
    const key = `${kind}/${id}`;
    let room = this.rooms.get(key);
    if (!room) {
      const created = new RelayRoom(kind, id, this.options);
      created.onKindMismatch = () => {
        for (const other of created.connections.keys()) {
          other.close(CloseCode.REFUSED, 'kind mismatch');
        }
        if (this.rooms.get(key) === created) {
          this.rooms.delete(key);
        }
        created.destroy();
      };
      room = created;
      this.rooms.set(key, room);
    }
    return room;
  }

  /** Take a WebSocket that just connected. */
  async handleConnection(socket: WebSocket, request: IncomingMessage): Promise<void> {
    const url = request.url ?? '';
    const path = parseRoomPath(url);
    const token = new URLSearchParams(url.split('?')[1] ?? '').get('token');
    // Frames that come while access is being decided wait here.
    const early: Uint8Array[] = [];
    const buffer = (data: unknown) => early.push(asBytes(data));
    socket.on('message', buffer);

    if (!path || !isKind(path.kind)) {
      socket.close(CloseCode.UNKNOWN_KIND, 'unknown kind');
      return;
    }
    if (this.options.requireToken && !token) {
      socket.close(CloseCode.NO_TOKEN, 'no token');
      return;
    }
    const kind = path.kind;
    let access: RelayAccess | false = {};
    if (this.options.authorize) {
      try {
        access = await this.options.authorize({ kind, id: path.id, token, request });
      } catch (error) {
        if (error instanceof ConnectionRefused) {
          socket.close(error.code, error.reason);
          return;
        }
        access = false;
      }
    }
    if (access === false) {
      socket.close(CloseCode.REFUSED, 'refused');
      return;
    }
    const room = this.room(kind, path.id);

    const connection: Connection = {
      readOnly: access.readOnly === true,
      presenceKeys: new Set(),
      alive: true,
    };
    room.connections.set(socket, connection);
    // The first frame: what this connection may do.
    socket.send(encodeWelcome({ access: connection.readOnly ? 'view' : 'update', kind }));

    const interval = setInterval(() => {
      if (!connection.alive) {
        socket.terminate();
        return;
      }
      connection.alive = false;
      socket.ping();
    }, this.options.pingIntervalMs ?? 30_000);
    socket.on('pong', () => {
      connection.alive = true;
    });

    const onMessage = (data: unknown, isBinary?: boolean) => {
      connection.alive = true;
      if (isBinary === false) {
        socket.send(encodeError({ code: 'invalid', message: 'Text frames are not part of the protocol.' }));
        return;
      }
      this.receive(room, socket, connection, asBytes(data));
    };
    socket.off('message', buffer);
    socket.on('message', onMessage);
    socket.on('close', () => {
      clearInterval(interval);
      room.connections.delete(socket);
      if (room.destroyed) {
        return;
      }
      for (const key of connection.presenceKeys) {
        room.presence.delete(key);
      }
    });
    socket.on('error', () => {
      socket.terminate();
    });
    for (const bytes of early) {
      this.receive(room, socket, connection, bytes);
    }
  }

  /** Close every connection and forget every room. */
  close(): void {
    for (const room of this.rooms.values()) {
      for (const socket of room.connections.keys()) {
        socket.terminate();
      }
      room.destroy();
    }
    this.rooms.clear();
  }

  private receive(room: RelayRoom, socket: WebSocket, connection: Connection, bytes: Uint8Array): void {
    if (room.destroyed) {
      // A frame that was on its way when the room was dropped.
      return;
    }
    if (bytes.length === 0) {
      socket.send(encodeError({ code: 'invalid', message: 'Empty frame.' }));
      return;
    }
    const { type, payload } = decodeFrame(bytes);
    switch (type) {
      case MessageType.SYNC_REQUEST: {
        try {
          if (isEmptyVersion(payload)) {
            socket.send(encodeFrame(MessageType.SYNC_SNAPSHOT, room.snapshotBytes()));
          } else {
            const theirs = VersionVector.decode(payload);
            const order = room.doc.oplogVersion().compare(theirs);
            if (order === undefined || order > 0) {
              socket.send(
                encodeFrame(MessageType.UPDATE, room.doc.export({ mode: 'update', from: theirs })),
              );
            }
          }
          socket.send(encodeFrame(MessageType.SYNC_DONE, room.doc.oplogVersion().encode()));
        } catch (error) {
          socket.send(encodeError({ code: 'invalid', message: `Unreadable version: ${messageOf(error)}` }));
        }
        break;
      }
      case MessageType.UPDATE: {
        if (connection.readOnly) {
          socket.send(encodeError({ code: 'read_only', message: 'This connection may not edit the room.' }));
          break;
        }
        // Relayed as it came, once imported: no decoding, no encoding.
        room.receiveUpdate(socket, bytes, payload);
        break;
      }
      case MessageType.PRESENCE: {
        const off = room.presence.subscribe((event) => {
          for (const key of event.added) {
            connection.presenceKeys.add(key);
          }
          for (const key of event.updated) {
            connection.presenceKeys.add(key);
          }
        });
        try {
          room.presence.apply(payload);
        } catch (error) {
          socket.send(encodeError({ code: 'invalid', message: `Unreadable presence: ${messageOf(error)}` }));
          off();
          break;
        }
        off();
        room.broadcast(bytes, socket);
        break;
      }
      case MessageType.PRESENCE_REQUEST:
        socket.send(encodeFrame(MessageType.PRESENCE, room.presence.encodeAll()));
        break;
      case MessageType.PING:
        // Answered once the updates received before it are imported: the
        // PONG says the room holds them (a client's confirmation of its edits).
        room.afterImport(() => {
          if (socket.readyState === socket.OPEN) {
            socket.send(payload.length === 0 ? PONG_FRAME : encodeFrame(MessageType.PONG, Uint8Array.from(payload)));
          }
        });
        break;
      case MessageType.PONG:
        break;
      default:
        socket.send(encodeError({ code: 'invalid', message: `Unknown frame type ${type}.` }));
    }
  }
}

function asBytes(data: unknown): Uint8Array {
  if (data instanceof Uint8Array) {
    return data;
  }
  if (data instanceof ArrayBuffer) {
    return new Uint8Array(data);
  }
  if (Array.isArray(data)) {
    return Buffer.concat(data as Buffer[]);
  }
  return new Uint8Array(0);
}

function messageOf(error: unknown): string {
  return String((error as Error)?.message ?? error);
}

export type RelayServer = {
  relay: Relay;
  port: number;
  /** The base URL to give `joinRoom`. */
  url: string;
  close(): Promise<void>;
};

/** Start an HTTP server whose every WebSocket upgrade is a room of the relay. */
export function startRelayServer(
  options: RelayOptions & { port?: number; host?: string } = {},
): Promise<RelayServer> {
  const { port = 3002, host = 'localhost', ...relayOptions } = options;
  const relay = new Relay(relayOptions);
  const sockets = new WebSocketServer({ noServer: true });
  const server = http.createServer((_request, response) => {
    response.writeHead(200, { 'Content-Type': 'text/plain' });
    response.end('loro-sync relay');
  });
  server.on('upgrade', (request, socket, head) => {
    sockets.handleUpgrade(request, socket, head, (ws) => {
      void relay.handleConnection(ws, request);
    });
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, () => {
      const address = server.address() as { port: number };
      resolve({
        relay,
        port: address.port,
        url: `ws://${host}:${address.port}`,
        close: () =>
          new Promise<void>((done) => {
            relay.close();
            // Every socket, also one a room no longer counts.
            for (const socket of sockets.clients) {
              socket.terminate();
            }
            sockets.close();
            server.close(() => done());
            server.closeAllConnections?.();
          }),
      });
    });
  });
}
