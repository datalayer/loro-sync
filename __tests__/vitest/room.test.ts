/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { LoroDoc } from 'loro-crdt';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { MessageType, joinRoom, type Room, type RoomError } from '../../src';
import { ConnectionRefused, startRelayServer, type RelayServer } from '../../src/server';

const ada = { id: 'u-ada', name: 'Ada', color: '#aa0000' };
const grace = { id: 'u-grace', name: 'Grace', color: '#0000aa' };

/** Long enough for what a join itself sends (the meta of a room its clients seed) to be through. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 50));

describe('a room against the relay', () => {
  let server: RelayServer;
  const rooms: Room[] = [];
  const join = <K extends Parameters<typeof joinRoom>[0]>(options: K) => {
    const room = joinRoom({ presenceThrottleMs: 0, ...options });
    rooms.push(room);
    return room;
  };

  beforeAll(async () => {
    server = await startRelayServer({
      port: 0,
      host: '127.0.0.1',
      authorize: ({ token }) => {
        if (token === 'nope') {
          return false;
        }
        return { readOnly: token === 'reader' };
      },
    });
  });

  afterEach(() => {
    while (rooms.length > 0) {
      rooms.pop()!.close();
    }
  });

  afterAll(async () => {
    await server.close();
  });

  it('first join: a snapshot, then synced, with the meta and the seed the server wrote', async () => {
    const room = join({ url: server.url, kind: 'notebook', id: 'first', user: ada });
    expect(room.status).toBe('connecting');
    expect(room.synced).toBe(false);
    await room.whenSynced();
    expect(room.status).toBe('connected');
    expect(room.stats.snapshotsReceived).toBe(1);
    expect(room.stats.updatesReceived).toBe(0);
    // Nothing local: the client sent no update.
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(room.stats.updatesSent).toBe(0);
    expect(room.doc.getMap('meta').toJSON()).toEqual({ kind: 'notebook', schema: 1 });
    expect(room.doc.getTree('notebook').roots()).toHaveLength(1);
  });

  it('a room its clients seed gets its meta from the first peer, once', async () => {
    const first = join({ url: server.url, kind: 'spreadsheet', id: 'opaque', user: ada });
    await first.whenSynced();
    expect(first.doc.toJSON()).toEqual({ meta: { kind: 'spreadsheet', schema: 1 } });
    const relayRoom = server.relay.getRoom('spreadsheet', 'opaque')!;
    await vi.waitFor(() =>
      expect(relayRoom.doc.toJSON()).toEqual({ meta: { kind: 'spreadsheet', schema: 1 } }),
    );
    expect(first.stats.updatesSent).toBe(1);
    const second = join({ url: server.url, kind: 'spreadsheet', id: 'opaque', user: grace });
    await second.whenSynced();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(second.doc.toJSON()).toEqual({ meta: { kind: 'spreadsheet', schema: 1 } });
    expect(second.stats.updatesSent).toBe(0);
    // A binding's seed runs for the peer that finds the room empty, never for the next.
    const seeds: string[] = [];
    const seedOf = (name: string) => (doc: LoroDoc) => {
      seeds.push(name);
      doc.getMap('workbook').set('version', 1);
    };
    const s1 = join({ url: server.url, kind: 'spreadsheet', id: 'seeded', user: ada, seed: seedOf('first') });
    await s1.whenSynced();
    await vi.waitFor(() =>
      expect(server.relay.getRoom('spreadsheet', 'seeded')!.doc.getMap('workbook').get('version')).toBe(1),
    );
    const s2 = join({ url: server.url, kind: 'spreadsheet', id: 'seeded', user: grace, seed: seedOf('second') });
    await s2.whenSynced();
    expect(seeds).toEqual(['first']);
    expect(s2.doc.getMap('workbook').get('version')).toBe(1);
    // The same id as another kind is another room.
    const deck = join({ url: server.url, kind: 'deck', id: 'opaque', user: ada });
    await deck.whenSynced();
    expect(deck.doc.getMap('meta').get('kind')).toBe('deck');
  });

  it('carries each local commit to the other peer as update bytes, never a snapshot', async () => {
    const a = join({ url: server.url, kind: 'spreadsheet', id: 'pair', user: ada });
    const b = join({ url: server.url, kind: 'spreadsheet', id: 'pair', user: grace });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    await settle();
    const sentBefore = a.stats.bytesSent;
    const base = { sent: a.stats.updatesSent, received: b.stats.updatesReceived };
    a.doc.getMap('cells').set('A1', 42);
    a.doc.commit();
    await vi.waitFor(() => expect(b.doc.getMap('cells').get('A1')).toBe(42));
    expect(b.stats.snapshotsReceived).toBe(1);
    expect(b.stats.updatesReceived - base.received).toBe(1);
    expect(a.stats.updatesSent - base.sent).toBe(1);
    // One small frame for one small edit.
    expect(a.stats.bytesSent - sentBefore).toBeLessThan(200);
    // And back.
    b.doc.getMap('cells').set('B2', 'x');
    b.doc.commit();
    await vi.waitFor(() => expect(a.doc.getMap('cells').get('B2')).toBe('x'));
  });

  it('batches the commits of one task into one frame', async () => {
    const a = join({ url: server.url, kind: 'spreadsheet', id: 'batch', user: ada });
    const b = join({ url: server.url, kind: 'spreadsheet', id: 'batch', user: grace });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    await settle();
    const base = { sent: a.stats.updatesSent, received: b.stats.updatesReceived };
    for (let i = 0; i < 50; i++) {
      a.doc.getMap('cells').set(`A${i}`, i);
      a.doc.commit();
    }
    await vi.waitFor(() => expect(b.doc.getMap('cells').get('A49')).toBe(49));
    expect(a.stats.updatesSent - base.sent).toBe(1);
    expect(b.stats.updatesReceived - base.received).toBe(1);
    expect(b.doc.getMap('cells').toJSON()).toEqual(a.doc.getMap('cells').toJSON());
  });

  it('a client that already has the document gets only what it misses', async () => {
    const a = join({ url: server.url, kind: 'document', id: 'catchup', user: ada });
    await a.whenSynced();
    const text = a.doc.getText('body');
    text.insert(0, 'x'.repeat(20_000));
    a.doc.commit();
    await vi.waitFor(() =>
      expect(server.relay.getRoom('document', 'catchup')!.doc.getText('body').length).toBe(20_000),
    );

    // B starts from a copy of what A had, as a local cache would give.
    const cached = new LoroDoc();
    cached.import(a.doc.export({ mode: 'snapshot' }));
    text.insert(0, 'new ');
    a.doc.commit();
    await vi.waitFor(() =>
      expect(server.relay.getRoom('document', 'catchup')!.doc.getText('body').length).toBe(20_004),
    );

    const b = join({ url: server.url, kind: 'document', id: 'catchup', user: grace, doc: cached });
    await b.whenSynced();
    expect(b.doc.getText('body').toString().startsWith('new x')).toBe(true);
    expect(b.stats.snapshotsReceived).toBe(0);
    expect(b.stats.updatesReceived).toBe(1);
    // The 20 000 characters did not travel again.
    expect(b.stats.bytesReceived).toBeLessThan(500);
    expect(b.stats.updatesSent).toBe(0);
  });

  it('reconnects with its version vector, receives the gap and sends what it wrote offline', async () => {
    const a = join({ url: server.url, kind: 'document', id: 'gap', user: ada });
    const b = join({ url: server.url, kind: 'document', id: 'gap', user: grace, reconnectMinMs: 20 });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    a.doc.getText('body').insert(0, 'y'.repeat(10_000));
    a.doc.commit();
    await vi.waitFor(() => expect(b.doc.getText('body').length).toBe(10_000));

    b.disconnect();
    expect(b.status).toBe('disconnected');
    expect(b.synced).toBe(false);
    // Both write while B is away.
    a.doc.getMap('notes').set('a', 1);
    a.doc.commit();
    b.doc.getMap('notes').set('b', 2);
    b.doc.commit();
    const before = { ...b.stats };

    b.connect();
    await b.whenSynced();
    expect(b.doc.getMap('notes').toJSON()).toEqual({ a: 1, b: 2 });
    await vi.waitFor(() => expect(a.doc.getMap('notes').toJSON()).toEqual({ a: 1, b: 2 }));
    // No snapshot again, one catch-up update in, one update out, and neither carries the text.
    expect(b.stats.snapshotsReceived - before.snapshotsReceived).toBe(0);
    expect(b.stats.updatesReceived - before.updatesReceived).toBe(1);
    expect(b.stats.updatesSent - before.updatesSent).toBe(1);
    expect(b.stats.bytesReceived - before.bytesReceived).toBeLessThan(500);
    expect(b.stats.bytesSent - before.bytesSent).toBeLessThan(500);
  });

  it('opens a new connection by itself when the server drops it', async () => {
    const a = join({ url: server.url, kind: 'deck', id: 'drop', user: ada, reconnectMinMs: 20 });
    await a.whenSynced();
    const statuses: string[] = [];
    a.on('status', (status) => statuses.push(status));
    const room = server.relay.getRoom('deck', 'drop')!;
    for (const socket of room.connections.keys()) {
      socket.terminate();
    }
    room.doc.getMap('components').set('c1', 'while away');
    room.doc.commit();
    await vi.waitFor(() => expect(statuses).toEqual(['disconnected', 'connecting', 'connected']));
    await a.whenSynced();
    expect(a.doc.getMap('components').get('c1')).toBe('while away');
    expect(a.stats.connections).toBe(2);
  });

  it('reconnects after a room restart (1012), a slow connection (1013) and a shutdown (1001)', async () => {
    const a = join({ url: server.url, kind: 'deck', id: 'codes', user: ada, reconnectMinMs: 10 });
    await a.whenSynced();
    for (const [at, code] of [1012, 1013, 1001].entries()) {
      for (const socket of server.relay.getRoom('deck', 'codes')!.connections.keys()) {
        socket.close(code, 'again');
      }
      await vi.waitFor(() => expect(a.stats.connections).toBe(at + 2));
      await a.whenSynced();
    }
    expect(a.status).toBe('connected');
  });

  it('opens another socket when the connection goes silent without closing', async () => {
    const a = join({
      url: server.url,
      kind: 'deck',
      id: 'silent',
      user: ada,
      pingIntervalMs: 60,
      reconnectMinMs: 20,
    });
    await a.whenSynced();
    const room = server.relay.getRoom('deck', 'silent')!;
    // The server side stops reading and answering, as a socket behind a dead proxy does.
    for (const socket of room.connections.keys()) {
      (socket as unknown as { _socket: { pause(): void } })._socket.pause();
      room.connections.delete(socket);
    }
    room.doc.getMap('components').set('c1', 'missed');
    room.doc.commit();
    await vi.waitFor(() => expect(a.doc.getMap('components').get('c1')).toBe('missed'), {
      timeout: 5000,
    });
    expect(a.stats.connections).toBe(2);
    expect(a.synced).toBe(true);
  });

  it('a token given as a function is kept for the reconnections and renewed once when refused', async () => {
    const valid = new Set(['t1']);
    const strict = await startRelayServer({
      port: 0,
      host: '127.0.0.1',
      authorize: ({ token }) => (token !== null && valid.has(token) ? {} : false),
    });
    const closeAll = (code: number, reason: string) => {
      for (const socket of strict.relay.getRoom('notebook', 'tokens')!.connections.keys()) {
        socket.close(code, reason);
      }
    };
    try {
      const asked: string[] = [];
      const a = join({
        url: strict.url,
        kind: 'notebook',
        id: 'tokens',
        user: ada,
        reconnectMinMs: 10,
        token: async () => {
          asked.push(`t${asked.length + 1}`);
          return asked[asked.length - 1];
        },
      });
      const errors: RoomError[] = [];
      a.on('error', (error) => errors.push(error));
      await a.whenSynced();
      expect(asked).toEqual(['t1']);
      expect(a.lastClose).toBeNull();

      // A restart is rejoined with the token the room has.
      closeAll(1012, 'restart');
      await vi.waitFor(() => expect(a.stats.connections).toBe(2));
      await a.whenSynced();
      expect(asked).toEqual(['t1']);
      expect(a.lastClose).toEqual({ code: 1012, reason: 'restart' });

      // Its hour is over: refused, so a new one is asked, once, and the room is back.
      valid.clear();
      valid.add('t2');
      closeAll(4003, 'token expired');
      await vi.waitFor(() => expect(a.stats.connections).toBe(3));
      await a.whenSynced();
      expect(asked).toEqual(['t1', 't2']);
      expect(a.lastClose).toEqual({ code: 4003, reason: 'token expired' });

      // The same for a policy close.
      valid.clear();
      valid.add('t3');
      closeAll(1008, 'token revoked');
      await vi.waitFor(() => expect(a.stats.connections).toBe(4));
      await a.whenSynced();
      expect(asked).toEqual(['t1', 't2', 't3']);
      expect(errors).toEqual([]);

      // Refused with the new token too: final, and the room says why.
      valid.clear();
      closeAll(4003, 'access revoked');
      await vi.waitFor(() => expect(a.status).toBe('closed'));
      expect(asked).toEqual(['t1', 't2', 't3', 't4']);
      expect(a.stats.connections).toBe(5);
      expect(errors.map((e) => [e.code, e.fatal])).toEqual([['refused', true]]);
      expect(a.lastClose).toEqual({ code: 4003, reason: 'refused' });

      // A token given as a string is refused for good at the first 4003.
      valid.add('fixed');
      const b = join({ url: strict.url, kind: 'notebook', id: 'tokens', user: grace, token: 'fixed' });
      await b.whenSynced();
      closeAll(4003, 'token expired');
      await vi.waitFor(() => expect(b.status).toBe('closed'));
      expect(b.stats.connections).toBe(1);
      expect(b.lastClose).toEqual({ code: 4003, reason: 'token expired' });
    } finally {
      await strict.close();
    }
  });

  it('a room open elsewhere (4009) is retried until it is free, and says why it waits', async () => {
    let elsewhere = true;
    let attempts = 0;
    const exclusive = await startRelayServer({
      port: 0,
      host: '127.0.0.1',
      authorize: () => {
        attempts++;
        if (elsewhere) {
          throw new ConnectionRefused(4009, 'open elsewhere');
        }
        return {};
      },
    });
    try {
      const a = join({
        url: exclusive.url,
        kind: 'notebook',
        id: 'modes',
        user: ada,
        reconnectMinMs: 5,
        reconnectMaxMs: 20,
      });
      const errors: RoomError[] = [];
      a.on('error', (error) => errors.push(error));
      await vi.waitFor(() => expect(attempts).toBeGreaterThanOrEqual(3));
      // Not final: the room keeps trying.
      expect(a.status).not.toBe('closed');
      expect(a.synced).toBe(false);
      expect(a.lastClose).toEqual({ code: 4009, reason: 'open elsewhere' });
      expect(errors[0]).toEqual({ code: 'open_elsewhere', message: 'open elsewhere', fatal: false });
      elsewhere = false;
      await a.whenSynced();
      expect(a.status).toBe('connected');
    } finally {
      await exclusive.close();
    }
  });

  it('a read-only connection: the welcome says so at once, an update is refused, presence still flows', async () => {
    const writer = join({ url: server.url, kind: 'document', id: 'ro', user: ada, token: 'writer' });
    const reader = join({ url: server.url, kind: 'document', id: 'ro', user: grace, token: 'reader' });
    const flags: boolean[] = [];
    reader.on('readOnly', (readOnly) => flags.push(readOnly));
    await Promise.all([writer.whenSynced(), reader.whenSynced()]);
    // Known from the first frame, before anything was written.
    expect(reader.readOnly).toBe(true);
    expect(writer.readOnly).toBe(false);
    expect(flags).toEqual([true]);

    // What it writes stays local: nothing is sent, nothing is refused.
    const errors: RoomError[] = [];
    reader.on('error', (error) => errors.push(error));
    reader.doc.getMap('notes').set('mine', 1);
    reader.doc.commit();
    await settle();
    expect(reader.stats.updatesSent).toBe(0);
    expect(errors).toEqual([]);
    expect(server.relay.getRoom('document', 'ro')!.doc.getMap('notes').get('mine')).toBeUndefined();

    // A client that sends an update anyway is answered ERROR read_only.
    const { WebSocket: Raw } = await import('ws');
    const raw = new Raw(`${server.url}/document/ro?token=reader`);
    const frames: Buffer[] = [];
    raw.on('message', (data) => frames.push(data as Buffer));
    await new Promise((resolve) => raw.on('open', resolve));
    raw.send(Uint8Array.from([MessageType.UPDATE, ...reader.doc.export({ mode: 'update' })]));
    await vi.waitFor(() => expect(frames.some((frame) => frame[0] === MessageType.ERROR)).toBe(true));
    expect(frames[0][0]).toBe(MessageType.WELCOME);
    expect(JSON.parse(frames[0].subarray(1).toString('utf8'))).toEqual({ access: 'view', kind: 'document' });
    const refused = frames.find((frame) => frame[0] === MessageType.ERROR)!;
    expect(JSON.parse(refused.subarray(1).toString('utf8')).code).toBe('read_only');
    raw.close();
    expect(writer.doc.getMap('notes').get('mine')).toBeUndefined();

    // The writer's edits still arrive, and presence goes both ways.
    writer.doc.getMap('notes').set('theirs', 3);
    writer.doc.commit();
    await vi.waitFor(() => expect(reader.doc.getMap('notes').get('theirs')).toBe(3));
    reader.presence.setLocal({ selection: { anchor: 'YQ==', focus: 'YQ==' }, focused: true });
    writer.presence.setLocal({ selection: null, focused: true });
    await vi.waitFor(() => expect(writer.presence.peers().map((p) => p.name)).toEqual(['Grace']));
    await vi.waitFor(() => expect(reader.presence.peers().map((p) => p.name)).toEqual(['Ada']));
    expect(writer.presence.peers()[0].selection).toEqual({ anchor: 'YQ==', focus: 'YQ==' });
  });

  it('a read-only peer with local edits sends nothing at the handshake', async () => {
    const offline = new LoroDoc();
    offline.getMap('notes').set('local', 1);
    offline.commit();
    const reader = join({
      url: server.url,
      kind: 'document',
      id: 'ro-known',
      user: grace,
      token: 'reader',
      doc: offline,
    });
    const errors: RoomError[] = [];
    reader.on('error', (error) => errors.push(error));
    await reader.whenSynced();
    await settle();
    expect(reader.readOnly).toBe(true);
    expect(reader.stats.updatesSent).toBe(0);
    expect(errors).toEqual([]);
  });

  it('pending: from a local edit until the server confirmed it holds it, one PING in flight', async () => {
    const a = join({ url: server.url, kind: 'document', id: 'pending', user: ada });
    await a.whenSynced();
    await settle();
    expect(a.pending).toBe(false);
    const changes: boolean[] = [];
    a.on('pending', (pending) => changes.push(pending));
    const relayRoom = server.relay.getRoom('document', 'pending')!;
    const framesBefore = a.stats.framesSent;
    // A burst of edits in three tasks: one transition each way.
    for (const word of ['a', 'b', 'c']) {
      a.doc.getText('body').insert(0, word);
      a.doc.commit();
      expect(a.pending).toBe(true);
      await Promise.resolve();
    }
    await vi.waitFor(() => expect(a.pending).toBe(false));
    expect(changes).toEqual([true, false]);
    // When it says so, the room holds every edit.
    expect(relayRoom.doc.getText('body').toString()).toBe('cba');
    // Three updates and at most two confirmations: never one PING per edit.
    expect(a.stats.framesSent - framesBefore).toBeLessThanOrEqual(5);
  });

  it('pending: edits made offline stay pending until the reconnection confirms them', async () => {
    const a = join({ url: server.url, kind: 'document', id: 'pending-offline', user: ada });
    await a.whenSynced();
    await settle();
    a.disconnect();
    a.doc.getMap('notes').set('offline', 1);
    a.doc.commit();
    expect(a.pending).toBe(true);
    await settle();
    expect(a.pending).toBe(true);
    a.connect();
    await a.whenSynced();
    await vi.waitFor(() => expect(a.pending).toBe(false));
    expect(server.relay.getRoom('document', 'pending-offline')!.doc.getMap('notes').get('offline')).toBe(1);
  });

  it('pending: a read-only connection never is', async () => {
    const reader = join({ url: server.url, kind: 'document', id: 'pending-ro', user: grace, token: 'reader' });
    await reader.whenSynced();
    reader.doc.getMap('notes').set('mine', 1);
    reader.doc.commit();
    expect(reader.pending).toBe(false);
  });

  it('stops for good when refused, when the kind is unknown and when the room is another kind', async () => {
    const refused = join({ url: server.url, kind: 'document', id: 'x', user: ada, token: 'nope' });
    const errors: RoomError[] = [];
    refused.on('error', (error) => errors.push(error));
    await expect(refused.whenSynced()).rejects.toThrow();
    expect(refused.status).toBe('closed');
    expect(errors.map((e) => [e.code, e.fatal])).toEqual([['refused', true]]);

    // A document it already holds, joined as a deck: the room stops before sending anything.
    const held = new LoroDoc();
    held.getMap('meta').set('kind', 'document');
    held.commit();
    const wrong = join({ url: server.url, kind: 'deck', id: 'typed', user: grace, doc: held });
    const wrongErrors: RoomError[] = [];
    wrong.on('error', (error) => wrongErrors.push(error));
    await expect(wrong.whenSynced()).rejects.toThrow();
    expect(wrongErrors.map((e) => [e.code, e.fatal])).toEqual([['kind_mismatch', true]]);
    expect(wrong.status).toBe('closed');
    expect(wrong.stats.updatesSent).toBe(0);

    // The server says so too, to a client that sends another kind's meta.
    const other = new LoroDoc();
    other.getMap('meta').set('kind', 'notebook');
    other.commit();
    const { WebSocket: Raw } = await import('ws');
    const raw = new Raw(`${server.url}/deck/typed-raw`);
    const received: number[][] = [];
    raw.on('message', (data) => received.push(Array.from(data as Buffer)));
    const closed = new Promise<number>((resolve) => raw.on('close', (closeCode) => resolve(closeCode)));
    await new Promise((resolve) => raw.on('open', resolve));
    raw.send(Uint8Array.from([MessageType.UPDATE, ...other.export({ mode: 'update' })]));
    expect(await closed).toBe(4003);
    const error = received.find((frame) => frame[0] === MessageType.ERROR)!;
    expect(JSON.parse(Buffer.from(error.slice(1)).toString('utf8')).code).toBe('kind_mismatch');
    expect(server.relay.getRoom('deck', 'typed-raw')).toBeUndefined();

    expect(() => joinRoom({ url: server.url, kind: 'sheet' as never, id: 'x', user: ada })).toThrow(
      /unknown kind/,
    );
    // A server that does not know the kind closes with 4004.
    const { WebSocket: Socket } = await import('ws');
    const code = await new Promise<number>((resolve) => {
      const socket = new Socket(`${server.url}/sheet/x`);
      socket.on('close', (closeCode) => resolve(closeCode));
    });
    expect(code).toBe(4004);
  });

  it('a relay that requires a token closes a connection without one with 4001', async () => {
    const strict = await startRelayServer({ port: 0, host: '127.0.0.1', requireToken: true });
    try {
      const room = join({ url: strict.url, kind: 'document', id: 'x', user: ada });
      const errors: RoomError[] = [];
      room.on('error', (error) => errors.push(error));
      await expect(room.whenSynced()).rejects.toThrow();
      expect(errors.map((e) => [e.code, e.fatal])).toEqual([['no_token', true]]);
      const ok = join({ url: strict.url, kind: 'document', id: 'x', user: ada, token: 't' });
      await ok.whenSynced();
    } finally {
      await strict.close();
    }
  });

  it('answers a PING with a PONG, and speaks binary frames only', async () => {
    const { WebSocket: Socket } = await import('ws');
    const socket = new Socket(`${server.url}/document/raw`);
    const frames: Array<{ data: Buffer; isBinary: boolean }> = [];
    socket.on('message', (data, isBinary) => frames.push({ data: data as Buffer, isBinary }));
    await new Promise((resolve) => socket.on('open', resolve));
    socket.send(Uint8Array.from([MessageType.SYNC_REQUEST]));
    socket.send(Uint8Array.from([MessageType.PING]));
    socket.send(Uint8Array.from([MessageType.PRESENCE_REQUEST]));
    // A fresh client may also say "nothing" as the one byte 0x00.
    socket.send(Uint8Array.from([MessageType.SYNC_REQUEST, 0]));
    await vi.waitFor(() => expect(frames.length).toBe(7));
    expect(frames.every((frame) => frame.isBinary)).toBe(true);
    expect(frames.map((frame) => frame.data[0])).toEqual([
      MessageType.WELCOME,
      MessageType.SYNC_SNAPSHOT,
      MessageType.SYNC_DONE,
      MessageType.PONG,
      MessageType.PRESENCE,
      MessageType.SYNC_SNAPSHOT,
      MessageType.SYNC_DONE,
    ]);
    socket.close();
  });
});

describe('presence', () => {
  let server: RelayServer;
  const rooms: Room[] = [];
  const join = <K extends Parameters<typeof joinRoom>[0]>(options: K) => {
    const room = joinRoom({ presenceThrottleMs: 0, ...options });
    rooms.push(room);
    return room;
  };

  beforeAll(async () => {
    server = await startRelayServer({ port: 0, host: '127.0.0.1' });
  });

  afterEach(() => {
    while (rooms.length > 0) {
      rooms.pop()!.close();
    }
  });

  afterAll(async () => {
    await server.close();
  });

  it('two rooms on one page do not see each other', async () => {
    // One page, one user, two rooms open: a document and a notebook.
    const docMine = join({ url: server.url, kind: 'document', id: 'iso-doc', user: ada });
    const nbMine = join({ url: server.url, kind: 'notebook', id: 'iso-nb', user: ada });
    const docTheirs = join({ url: server.url, kind: 'document', id: 'iso-doc', user: grace });
    await Promise.all([docMine.whenSynced(), nbMine.whenSynced(), docTheirs.whenSynced()]);

    docMine.presence.setLocal({ selection: { anchor: 'YQ==', focus: 'Yg==' }, focused: true });
    nbMine.presence.setLocal({ selection: { cell: 'c1' }, focused: false });
    docTheirs.presence.setLocal({ selection: null, focused: true });

    await vi.waitFor(() => expect(docMine.presence.peers()).toHaveLength(1));
    await vi.waitFor(() => expect(docTheirs.presence.peers()).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 50));

    // The document room: its two peers, nothing of the notebook.
    expect(Array.from(docMine.presence.states().keys()).sort()).toEqual(
      [docMine.peerId, docTheirs.peerId].sort(),
    );
    expect(docTheirs.presence.peers()[0]).toMatchObject({
      id: 'u-ada',
      name: 'Ada',
      color: '#aa0000',
      peerIds: [docMine.peerId],
      selection: { anchor: 'YQ==', focus: 'Yg==' },
      focused: true,
    });
    // The notebook room: the local peer alone.
    expect(Array.from(nbMine.presence.states().keys())).toEqual([nbMine.peerId]);
    expect(nbMine.presence.peers()).toEqual([]);
    expect(nbMine.presence.local()).toMatchObject({ kind: 'notebook', selection: { cell: 'c1' } });
    // And on the server, each room has its own store.
    expect(Object.keys(server.relay.getRoom('notebook', 'iso-nb')!.presence.getAllStates())).toEqual([
      nbMine.peerId,
    ]);
    expect(Object.keys(server.relay.getRoom('document', 'iso-doc')!.presence.getAllStates()).sort()).toEqual(
      [docMine.peerId, docTheirs.peerId].sort(),
    );
  });

  it('publishes the value the contract describes', async () => {
    const a = join({
      url: server.url,
      kind: 'spreadsheet',
      id: 'shape',
      user: { ...ada, avatarUrl: 'https://example.org/ada.png' },
    });
    await a.whenSynced();
    const selection = { sheet: 's1', zones: [{ left: 0, top: 0, right: 1, bottom: 1 }], active: { col: 0, row: 0 } };
    a.presence.setLocal({ selection, focused: true });
    const state = server.relay.getRoom('spreadsheet', 'shape')!;
    await vi.waitFor(() => expect(state.presence.get(a.peerId)).toBeDefined());
    const value = state.presence.get(a.peerId) as Record<string, unknown>;
    expect(Object.keys(value).sort()).toEqual(['at', 'focused', 'kind', 'selection', 'user']);
    expect(value.user).toEqual({ id: 'u-ada', name: 'Ada', color: '#aa0000', avatarUrl: 'https://example.org/ada.png' });
    expect(value.kind).toBe('spreadsheet');
    expect(value.selection).toEqual(selection);
    expect(value.focused).toBe(true);
    expect(typeof value.at).toBe('number');
    expect(/^\d+$/.test(a.peerId)).toBe(true);
  });

  it('shows two tabs of one user as one collaborator that keeps each selection', async () => {
    const watcher = join({ url: server.url, kind: 'notebook', id: 'tabs', user: grace });
    const tab1 = join({ url: server.url, kind: 'notebook', id: 'tabs', user: ada });
    const tab2 = join({ url: server.url, kind: 'notebook', id: 'tabs', user: ada });
    await Promise.all([watcher.whenSynced(), tab1.whenSynced(), tab2.whenSynced()]);
    tab1.presence.setLocal({ selection: { cell: 'c1' }, focused: false });
    tab2.presence.setLocal({ selection: { cell: 'c2' }, focused: true });
    await vi.waitFor(() => expect(watcher.presence.peers()[0]?.peerIds).toHaveLength(2));
    const [collaborator] = watcher.presence.peers();
    expect(watcher.presence.peers()).toHaveLength(1);
    expect(collaborator.id).toBe('u-ada');
    expect(collaborator.peerIds.sort()).toEqual([tab1.peerId, tab2.peerId].sort());
    // The focused tab leads; each tab's own selection is kept.
    expect(collaborator.selection).toEqual({ cell: 'c2' });
    expect(collaborator.focused).toBe(true);
    expect(collaborator.peers.find((p) => p.peerId === tab1.peerId)!.selection).toEqual({ cell: 'c1' });
    // The local user is not one of the others, even through its other tab:
    // that one is in `ownPeers()`, with its selection, and every peer is in `states()`.
    await vi.waitFor(() => expect(tab1.presence.states().size).toBe(2));
    expect(tab1.presence.peers()).toEqual([]);
    expect(tab1.presence.ownPeers().map((p) => [p.peerId, p.selection, p.focused])).toEqual([
      [tab2.peerId, { cell: 'c2' }, true],
    ]);
    expect(tab1.presence.ownPeers()).toBe(tab1.presence.ownPeers());
    expect(watcher.presence.ownPeers()).toEqual([]);
    // Somebody else arrives: one more collaborator for the tabs, still no Ada.
    watcher.presence.setLocal({ selection: { cell: 'c3' }, focused: true });
    await vi.waitFor(() => expect(tab1.presence.peers().map((c) => c.id)).toEqual(['u-grace']));
    expect(tab1.presence.ownPeers()).toHaveLength(1);
    // The other tab closes: nothing of the local user is left to draw.
    tab2.close();
    await vi.waitFor(() => expect(tab1.presence.ownPeers()).toEqual([]));
    // The same array until something changes.
    expect(watcher.presence.peers()).toBe(watcher.presence.peers());
  });

  it('a peer that leaves is gone for the others at once', async () => {
    const a = join({ url: server.url, kind: 'deck', id: 'leave', user: ada });
    const b = join({ url: server.url, kind: 'deck', id: 'leave', user: grace });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    const events: string[] = [];
    a.presence.subscribe((event) => {
      if (!event.local) {
        events.push(event.added.length ? 'added' : event.removed.length ? 'removed' : 'updated');
      }
    });
    b.presence.setLocal({ selection: { slide: 's1' }, focused: true });
    await vi.waitFor(() => expect(a.presence.peers()).toHaveLength(1));
    b.close();
    await vi.waitFor(() => expect(a.presence.peers()).toHaveLength(0));
    expect(events[0]).toBe('added');
    expect(events[events.length - 1]).toBe('removed');
  });

  it('a peer whose connection drops without leaving is removed by the server', async () => {
    const a = join({ url: server.url, kind: 'deck', id: 'crash', user: ada });
    const b = join({ url: server.url, kind: 'deck', id: 'crash', user: grace, reconnectMinMs: 5000 });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    b.presence.setLocal({ selection: { slide: 's1' }, focused: true });
    await vi.waitFor(() => expect(a.presence.peers()).toHaveLength(1));
    const room = server.relay.getRoom('deck', 'crash')!;
    for (const [socket, connection] of room.connections) {
      if (connection.presenceKeys.has(b.peerId)) {
        socket.terminate();
      }
    }
    await vi.waitFor(() => expect(a.presence.peers()).toHaveLength(0));
  });

  it('two writes in the same tick: the others see the second', async () => {
    // No throttle: each write would go to the store at once, and the store
    // keeps one value per millisecond.
    const a = join({ url: server.url, kind: 'notebook', id: 'same-tick', user: ada });
    const b = join({ url: server.url, kind: 'notebook', id: 'same-tick', user: grace });
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    const seen: unknown[] = [];
    b.presence.subscribe(() => seen.push(b.presence.peers()[0]?.selection ?? null));
    a.presence.setLocal({ selection: { cell: 'c1' }, focused: true });
    a.presence.setLocal({ selection: { cell: 'c2' } });
    a.presence.setLocal({ selection: { cell: 'c3' } });
    // The first went out at once: a lone write does not wait.
    expect(a.presence.states().get(a.peerId)!.selection).toEqual({ cell: 'c1' });
    await vi.waitFor(() => expect(b.presence.peers()[0]?.selection).toEqual({ cell: 'c3' }));
    expect(seen).toEqual([{ cell: 'c1' }, { cell: 'c3' }]);

    // Published now, right after a write: still the last value.
    await new Promise((resolve) => setTimeout(resolve, 5));
    a.presence.setLocal({ selection: { cell: 'c4' } });
    a.presence.setLocal({ selection: { cell: 'c5' } });
    a.presence.flush();
    await vi.waitFor(() => expect(b.presence.peers()[0]?.selection).toEqual({ cell: 'c5' }));

    // Leaving right after a write is seen too.
    await new Promise((resolve) => setTimeout(resolve, 5));
    a.presence.setLocal({ selection: { cell: 'c6' } });
    a.presence.leave();
    await vi.waitFor(() => expect(b.presence.peers()).toEqual([]));
    expect(a.presence.states().has(a.peerId)).toBe(false);
  });

  it('throttles: many moves in a row are few frames, and the last one arrives', async () => {
    const a = joinRoom({ url: server.url, kind: 'notebook', id: 'throttle', user: ada, presenceThrottleMs: 80 });
    const b = joinRoom({ url: server.url, kind: 'notebook', id: 'throttle', user: grace });
    rooms.push(a, b);
    await Promise.all([a.whenSynced(), b.whenSynced()]);
    const before = a.stats.framesSent;
    for (let i = 0; i < 200; i++) {
      a.presence.setLocal({ selection: { cell: `c${i}` }, focused: true });
    }
    expect(a.presence.local()!.selection).toEqual({ cell: 'c199' });
    await vi.waitFor(() => expect(b.presence.peers()[0]?.selection).toEqual({ cell: 'c199' }));
    // The first at once, the last after the throttle: two frames for 200 moves.
    expect(a.stats.framesSent - before).toBe(2);
  });
});
