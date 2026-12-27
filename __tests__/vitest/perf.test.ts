/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * What the transport costs, measured: a keystroke must cost the same in a
 * small and in a large document, and a reconnect must not carry the document.
 */

import { LoroDoc } from 'loro-crdt';
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import { joinRoom, type Room } from '../../src';
import { startRelayServer, type RelayServer } from '../../src/server';

const user = { id: 'u', name: 'U', color: '#000' };

function documentOf(characters: number): LoroDoc {
  const doc = new LoroDoc();
  const text = doc.getText('body');
  const line = 'The quick brown fox jumps over the lazy dog. ';
  for (let written = 0; written < characters; written += line.length) {
    text.insert(text.length, line);
    if (written % (line.length * 50) === 0) {
      doc.commit();
    }
  }
  doc.commit();
  return doc;
}

async function keystrokes(room: Room, count: number): Promise<{ micros: number; bytes: number; frames: number }> {
  const text = room.doc.getText('body');
  const before = { ...room.stats };
  const start = performance.now();
  for (let i = 0; i < count; i++) {
    text.insert(Math.min(10 + i, text.length), 'k');
    room.doc.commit();
    // One task per keystroke, as typing is.
    await Promise.resolve();
  }
  const micros = ((performance.now() - start) * 1000) / count;
  return {
    micros,
    bytes: (room.stats.bytesSent - before.bytesSent) / count,
    frames: room.stats.framesSent - before.framesSent,
  };
}

describe('the cost of the transport', () => {
  let server: RelayServer;
  const rooms: Room[] = [];

  beforeAll(async () => {
    server = await startRelayServer({ port: 0, host: '127.0.0.1' });
  });

  afterAll(async () => {
    rooms.forEach((room) => room.close());
    await server.close();
  });

  it('a keystroke costs the same in a 1 KB and in a 1 MB document', async () => {
    const small = joinRoom({ url: server.url, kind: 'document', id: 'small', user, doc: documentOf(1_000) });
    const large = joinRoom({ url: server.url, kind: 'document', id: 'large', user, doc: documentOf(1_000_000) });
    rooms.push(small, large);
    await Promise.all([small.whenSynced(), large.whenSynced()]);
    await vi.waitFor(() =>
      expect(server.relay.getRoom('document', 'large')!.doc.getText('body').length).toBeGreaterThan(999_000),
    );
    // Warm up, then measure.
    await keystrokes(small, 50);
    await keystrokes(large, 50);
    const inSmall = await keystrokes(small, 500);
    const inLarge = await keystrokes(large, 500);
    console.log(
      `keystroke: 1 KB doc ${inSmall.micros.toFixed(1)} µs, ${inSmall.bytes.toFixed(0)} bytes/frame; ` +
        `1 MB doc ${inLarge.micros.toFixed(1)} µs, ${inLarge.bytes.toFixed(0)} bytes/frame`,
    );
    // One frame per keystroke, of the size of the edit and not of the document.
    expect(inSmall.frames).toBe(500);
    expect(inLarge.frames).toBe(500);
    expect(inLarge.bytes).toBeLessThan(200);
    expect(Math.abs(inLarge.bytes - inSmall.bytes)).toBeLessThan(40);
    // Loose: the large document may not cost an order of magnitude more.
    expect(inLarge.micros).toBeLessThan(Math.max(inSmall.micros * 10, 500));
    await vi.waitFor(() =>
      expect(server.relay.getRoom('document', 'large')!.doc.getText('body').length).toBe(
        large.doc.getText('body').length,
      ),
    );
  });

  it('a reconnect to a 1 MB document carries a version vector and the gap, not the document', async () => {
    const large = rooms[1];
    const snapshotSize = large.doc.export({ mode: 'snapshot' }).length;
    large.disconnect();
    large.doc.getText('body').insert(0, 'offline ');
    large.doc.commit();
    const relayDoc = server.relay.getRoom('document', 'large')!.doc;
    relayDoc.getText('body').insert(relayDoc.getText('body').length, ' online');
    relayDoc.commit();
    const before = { ...large.stats };
    const start = performance.now();
    large.connect();
    await large.whenSynced();
    const millis = performance.now() - start;
    const sent = large.stats.bytesSent - before.bytesSent;
    const received = large.stats.bytesReceived - before.bytesReceived;
    console.log(
      `reconnect: ${millis.toFixed(1)} ms, ${sent} bytes sent, ${received} bytes received, snapshot is ${snapshotSize} bytes`,
    );
    expect(large.stats.snapshotsReceived - before.snapshotsReceived).toBe(0);
    expect(sent).toBeLessThan(600);
    expect(received).toBeLessThan(600);
    expect(large.doc.getText('body').toString().startsWith('offline ')).toBe(true);
    expect(large.doc.getText('body').toString().endsWith(' online')).toBe(true);
  });

  it('a first join costs one snapshot, kept by the relay between joins', async () => {
    const start = performance.now();
    const fresh = joinRoom({ url: server.url, kind: 'document', id: 'large', user });
    rooms.push(fresh);
    await fresh.whenSynced();
    console.log(
      `first join of the 1 MB document: ${(performance.now() - start).toFixed(1)} ms, ${fresh.stats.bytesReceived} bytes`,
    );
    expect(fresh.stats.snapshotsReceived).toBe(1);
    expect(fresh.doc.getText('body').length).toBe(rooms[1].doc.getText('body').length);
  });

  it('1000 selection moves in a row publish at most a few presence frames', async () => {
    const room = joinRoom({ url: server.url, kind: 'notebook', id: 'moves', user, presenceThrottleMs: 50 });
    rooms.push(room);
    await room.whenSynced();
    const before = room.stats.framesSent;
    const start = performance.now();
    for (let i = 0; i < 1000; i++) {
      room.presence.setLocal({ selection: { cell: `c${i}` }, focused: true });
    }
    const micros = ((performance.now() - start) * 1000) / 1000;
    await new Promise((resolve) => setTimeout(resolve, 120));
    const frames = room.stats.framesSent - before;
    console.log(`presence: ${micros.toFixed(2)} µs per setLocal, ${frames} frames for 1000 moves`);
    expect(frames).toBeLessThanOrEqual(2);
  });

  it('an update stays small and reaches every peer once when 24 peers type at once', async () => {
    const peers = 24;
    const rounds = 4;
    const crowd = Array.from({ length: peers }, () =>
      joinRoom({ url: server.url, kind: 'document', id: 'crowd', user, flush: 'microtask' }),
    );
    rooms.push(...crowd);
    await Promise.all(crowd.map((room) => room.whenSynced()));
    const relayRoom = server.relay.getRoom('document', 'crowd')!;
    const perRound: number[] = [];
    for (let round = 0; round < rounds; round++) {
      const before = crowd.map((room) => ({ ...room.stats }));
      // Everybody types before anybody hears of the others: one commit, one frame each.
      crowd.forEach((room, index) => {
        room.doc.getText('body').insert(0, String.fromCharCode(97 + ((index + round) % 26)));
        room.doc.commit();
      });
      await vi.waitFor(() => {
        const version = relayRoom.doc.oplogVersion();
        expect(relayRoom.doc.getText('body').length).toBe(peers * (round + 1));
        crowd.forEach((room) => expect(room.doc.oplogVersion().compare(version)).toBe(0));
      });
      const sent = crowd.map((room, index) => room.stats.bytesSent - before[index].bytesSent);
      perRound.push(sent.reduce((sum, bytes) => sum + bytes, 0) / peers);
      crowd.forEach((room, index) => {
        expect(room.stats.updatesSent - before[index].updatesSent).toBe(1);
        // Every other peer's edit once, and the relay's joins: a few per round. No echo.
        const received = room.stats.updatesReceived - before[index].updatesReceived;
        expect(received).toBeGreaterThanOrEqual(peers - 1);
        expect(received).toBeLessThanOrEqual(peers + 2);
      });
    }
    console.log(`24 peers at once: ${perRound.map((bytes) => bytes.toFixed(0)).join(', ')} bytes per update, by round`);
    // An update names the heads its author knew: without the relay's join
    // that is one per peer after the first round, some 100 bytes more.
    expect(perRound[rounds - 1]).toBeLessThan(perRound[0] + 40);
    expect(relayRoom.doc.oplogFrontiers().length).toBeLessThanOrEqual(8);
    const text = relayRoom.doc.getText('body').toString();
    crowd.forEach((room) => expect(room.doc.getText('body').toString()).toBe(text));
    // A late joiner still gets everything.
    const late = joinRoom({ url: server.url, kind: 'document', id: 'crowd', user });
    rooms.push(late);
    await late.whenSynced();
    expect(late.doc.getText('body').toString()).toBe(text);
  });
});
