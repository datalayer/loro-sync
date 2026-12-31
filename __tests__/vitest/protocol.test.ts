/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { describe, expect, it, vi } from 'vitest';

// The core must load without Lexical, React or Node's http.
vi.mock('lexical', () => {
  throw new Error('The core imported lexical.');
});
vi.mock('react', () => {
  throw new Error('The core imported react.');
});
vi.mock('http', () => {
  throw new Error('The core imported http.');
});
vi.mock('node:http', () => {
  throw new Error('The core imported node:http.');
});
vi.mock('ws', () => {
  throw new Error('The core imported ws.');
});

const core = await import('../../src');

describe('the protocol', () => {
  it('loads without Lexical, React or Node, and exports the room API', () => {
    expect(typeof core.joinRoom).toBe('function');
    expect(typeof core.Presence).toBe('function');
    expect(core.KINDS).toEqual(['document', 'deck', 'spreadsheet', 'notebook', 'board']);
    expect('Relay' in core).toBe(false);
    expect('LoroCollaborationPlugin' in core).toBe(false);
  });

  it('numbers the frames as the contract does', () => {
    expect(core.MessageType).toEqual({
      SYNC_REQUEST: 1,
      SYNC_SNAPSHOT: 2,
      UPDATE: 3,
      SYNC_DONE: 4,
      PRESENCE: 5,
      PRESENCE_REQUEST: 6,
      PING: 7,
      PONG: 8,
      ERROR: 9,
      WELCOME: 10,
    });
    expect(core.CloseCode).toEqual({
      GOING_AWAY: 1001,
      ROOM_RESTART: 1012,
      TRY_AGAIN: 1013,
      TOKEN_EXPIRED: 1008,
      OPEN_ELSEWHERE: 4009,
      NO_TOKEN: 4001,
      REFUSED: 4003,
      UNKNOWN_KIND: 4004,
    });
    expect([1000, 1001, 1006, 1008, 1012, 1013, 4009].some(core.isFatalCloseCode)).toBe(false);
    expect([1008, 4003].every(core.isRenewableCloseCode)).toBe(true);
    expect([1001, 1012, 1013, 4001, 4004, 4009].some(core.isRenewableCloseCode)).toBe(false);
    expect([core.CloseCode.TOKEN_EXPIRED, core.CloseCode.OPEN_ELSEWHERE]).toEqual([1008, 4009]);
    expect([4001, 4003, 4004].every(core.isFatalCloseCode)).toBe(true);
  });

  it('carries the welcome as UTF-8 JSON, and knows the two spellings of an empty version', () => {
    const frame = core.encodeWelcome({ access: 'view', kind: 'deck' });
    expect(frame[0]).toBe(0x0a);
    expect(JSON.parse(new TextDecoder().decode(frame.subarray(1)))).toEqual({ access: 'view', kind: 'deck' });
    expect(core.decodeWelcome(frame.subarray(1))).toEqual({ access: 'view', kind: 'deck' });
    expect(() => core.decodeWelcome(new TextEncoder().encode('{"access":"admin","kind":"deck"}'))).toThrow();
    expect(core.isEmptyVersion(new Uint8Array(0))).toBe(true);
    expect(core.isEmptyVersion(Uint8Array.from([0]))).toBe(true);
    expect(core.isEmptyVersion(Uint8Array.from([1, 2]))).toBe(false);
  });

  it('encodes a frame as the type byte then the payload, and reads it back without copying', () => {
    const payload = Uint8Array.from([10, 20, 30]);
    const frame = core.encodeFrame(core.MessageType.UPDATE, payload);
    expect(Array.from(frame)).toEqual([3, 10, 20, 30]);
    const decoded = core.decodeFrame(frame);
    expect(decoded.type).toBe(core.MessageType.UPDATE);
    expect(Array.from(decoded.payload)).toEqual([10, 20, 30]);
    // A view on the same bytes.
    expect(decoded.payload.buffer).toBe(frame.buffer);
    // An ArrayBuffer, as a browser WebSocket gives.
    expect(Array.from(core.decodeFrame(frame.buffer as ArrayBuffer).payload)).toEqual([10, 20, 30]);
  });

  it('encodes frames without payload as one byte, and refuses an empty frame', () => {
    expect(Array.from(core.encodeFrame(core.MessageType.SYNC_REQUEST))).toEqual([1]);
    expect(Array.from(core.PING_FRAME)).toEqual([7]);
    expect(Array.from(core.PONG_FRAME)).toEqual([8]);
    expect(Array.from(core.PRESENCE_REQUEST_FRAME)).toEqual([6]);
    expect(() => core.decodeFrame(new Uint8Array(0))).toThrow();
  });

  it('carries an error as UTF-8 JSON', () => {
    const frame = core.encodeError({ code: 'read_only', message: 'Lecture seule — ✓' });
    expect(frame[0]).toBe(core.MessageType.ERROR);
    expect(JSON.parse(new TextDecoder().decode(frame.subarray(1)))).toEqual({
      code: 'read_only',
      message: 'Lecture seule — ✓',
    });
    expect(core.decodeError(core.decodeFrame(frame).payload)).toEqual({
      code: 'read_only',
      message: 'Lecture seule — ✓',
    });
  });

  it('builds and parses room URLs', () => {
    expect(core.roomUrl('ws://h:1/', 'notebook', 'a b', 't&1')).toBe('ws://h:1/notebook/a%20b?token=t%261');
    expect(core.roomUrl('ws://h:1/api/v1', 'deck', 'd1')).toBe('ws://h:1/api/v1/deck/d1');
    expect(core.parseRoomPath('/api/v1/notebook/a%20b?token=x')).toEqual({ kind: 'notebook', id: 'a b' });
    expect(core.parseRoomPath('/only')).toBeNull();
  });

  it('round-trips the few bytes of a cursor through base64', () => {
    const bytes = Uint8Array.from([0, 1, 2, 250, 255]);
    expect(Array.from(core.base64ToBytes(core.bytesToBase64(bytes)))).toEqual([0, 1, 2, 250, 255]);
  });

  it('reads and writes the meta of a room', async () => {
    const { LoroDoc } = await import('loro-crdt');
    const doc = new LoroDoc();
    expect(core.readMeta(doc)).toBeNull();
    core.writeMeta(doc, 'spreadsheet');
    expect(core.readMeta(doc)).toEqual({ kind: 'spreadsheet', schema: 1 });
    expect(doc.toJSON()).toEqual({ meta: { kind: 'spreadsheet', schema: 1 } });
  });
});
