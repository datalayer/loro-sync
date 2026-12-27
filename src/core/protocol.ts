/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The wire protocol: binary WebSocket frames. Byte 0 is the type, the rest
 * is the payload. Nothing is JSON but the payload of an ERROR frame.
 */

import type { Kind } from './kinds';

export const MessageType = {
  /** Client to server: the client's encoded version vector, empty when it has nothing. */
  SYNC_REQUEST: 0x01,
  /** Server to client: a Loro snapshot, the answer to an empty SYNC_REQUEST. */
  SYNC_SNAPSHOT: 0x02,
  /** Both ways: Loro update bytes. */
  UPDATE: 0x03,
  /** Server to client: the server's encoded version vector, after the snapshot or the catch-up. */
  SYNC_DONE: 0x04,
  /** Both ways: EphemeralStore encoded bytes. */
  PRESENCE: 0x05,
  /** Client to server, empty: answered with a PRESENCE frame of everyone. */
  PRESENCE_REQUEST: 0x06,
  PING: 0x07,
  PONG: 0x08,
  /** Server to client: UTF-8 JSON `{"code","message"}`. */
  ERROR: 0x09,
  /**
   * Server to client, the first frame of a connection and again whenever the
   * access changes: UTF-8 JSON `{"access": "update" | "view", "kind"}`.
   */
  WELCOME: 0x0a,
} as const;

export type MessageType = (typeof MessageType)[keyof typeof MessageType];

export const CloseCode = {
  /** The server is shutting down: reconnect, with backoff. */
  GOING_AWAY: 1001,
  /** The room was evicted or is restarting: reconnect. */
  ROOM_RESTART: 1012,
  /** This connection could not keep up with the room: reconnect. */
  TRY_AGAIN: 1013,
  /**
   * The token expired or was revoked while connected: a token given as a
   * function is asked again, once; a token given as a string reconnects with
   * it and is refused (4003).
   */
  TOKEN_EXPIRED: 1008,
  /** No token: final. */
  NO_TOKEN: 4001,
  /** Refused: final, unless the token is a function, which is asked again, once. */
  REFUSED: 4003,
  /** Unknown kind: final. */
  UNKNOWN_KIND: 4004,
  /**
   * The room is open elsewhere in a way that excludes this one (a notebook
   * open in another collaboration mode): reconnect, with backoff, until the
   * other room empties.
   */
  OPEN_ELSEWHERE: 4009,
} as const;

/** The close codes after which a client does not reconnect. */
export function isFatalCloseCode(code: number | undefined): boolean {
  return code === CloseCode.NO_TOKEN || code === CloseCode.REFUSED || code === CloseCode.UNKNOWN_KIND;
}

/** The close codes after which a token that can be renewed is asked again, once. */
export function isRenewableCloseCode(code: number | undefined): boolean {
  return code === CloseCode.TOKEN_EXPIRED || code === CloseCode.REFUSED;
}

/** What a connection may do: `update` edits the room, `view` reads it. */
export type Access = 'update' | 'view';

export type Welcome = { access: Access; kind: string };

export type ErrorCode =
  | 'read_only'
  | 'kind_mismatch'
  | 'invalid'
  /** Told by the room itself, from a close code: 4001, 4003 (or 1008 twice), 4009. */
  | 'no_token'
  | 'refused'
  | 'open_elsewhere';

export type ProtocolError = { code: ErrorCode | string; message: string };

export type Frame = { type: number; payload: Uint8Array };

const EMPTY = new Uint8Array(0);

const encoder = new TextEncoder();
const decoder = new TextDecoder();

/** A frame: the type byte, then the payload. One allocation, one copy of the payload. */
export function encodeFrame(type: number, payload: Uint8Array = EMPTY): Uint8Array {
  const frame = new Uint8Array(payload.length + 1);
  frame[0] = type;
  if (payload.length > 0) {
    frame.set(payload, 1);
  }
  return frame;
}

/**
 * Read a frame. The payload is a view on the received bytes, not a copy.
 * Throws on an empty frame.
 */
export function decodeFrame(data: ArrayBuffer | Uint8Array): Frame {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  if (bytes.length === 0) {
    throw new Error('loro-sync: empty frame');
  }
  return { type: bytes[0], payload: bytes.subarray(1) };
}

export function encodeError(error: ProtocolError): Uint8Array {
  return encodeFrame(MessageType.ERROR, encoder.encode(JSON.stringify(error)));
}

export function decodeError(payload: Uint8Array): ProtocolError {
  const parsed = JSON.parse(decoder.decode(payload));
  return { code: String(parsed.code), message: String(parsed.message ?? '') };
}

export function encodeWelcome(welcome: Welcome): Uint8Array {
  return encodeFrame(MessageType.WELCOME, encoder.encode(JSON.stringify(welcome)));
}

export function decodeWelcome(payload: Uint8Array): Welcome {
  const parsed = JSON.parse(decoder.decode(payload));
  if (!parsed || (parsed.access !== 'update' && parsed.access !== 'view') || typeof parsed.kind !== 'string') {
    throw new Error('loro-sync: malformed WELCOME payload');
  }
  return { access: parsed.access, kind: parsed.kind };
}

/** A version vector payload that says "I have nothing": no byte, or the one byte 0x00. */
export function isEmptyVersion(payload: Uint8Array): boolean {
  return payload.length === 0 || (payload.length === 1 && payload[0] === 0);
}

/** The frames with no payload, encoded once. */
export const PING_FRAME = encodeFrame(MessageType.PING);
export const PONG_FRAME = encodeFrame(MessageType.PONG);
export const PRESENCE_REQUEST_FRAME = encodeFrame(MessageType.PRESENCE_REQUEST);

/** `<base>/<kind>/<id>`, with `?token=<token>` when there is one. */
export function roomUrl(base: string, kind: Kind, id: string, token?: string): string {
  const root = base.replace(/\/+$/, '');
  const path = `${root}/${kind}/${encodeURIComponent(id)}`;
  return token ? `${path}?token=${encodeURIComponent(token)}` : path;
}

/** The kind and id of a room path (`/<kind>/<id>`, any prefix before it), or null. */
export function parseRoomPath(path: string): { kind: string; id: string } | null {
  const parts = path.split('?')[0].split('/').filter(Boolean);
  if (parts.length < 2) {
    return null;
  }
  return {
    kind: parts[parts.length - 2],
    id: decodeURIComponent(parts[parts.length - 1]),
  };
}
