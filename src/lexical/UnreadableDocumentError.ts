/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import type {RoomError} from '../core/room';

/**
 * The room holds blocks of types this editor has no node registered for.
 *
 * The binding stops for good: it reads nothing more from the room and sends
 * nothing to it, the editor takes no input, and the host is told through
 * `onError`. Shaped as a fatal `RoomError`, so a host shows it where it shows
 * a refused room.
 */
export class UnreadableDocumentError extends Error implements RoomError {
  override readonly name = 'UnreadableDocumentError';
  readonly code = 'unreadable_document';
  readonly fatal = true;
  /** The node types the room holds and the editor has not registered, sorted. */
  readonly types: string[];

  constructor(types: Iterable<string>) {
    const sorted = Array.from(new Set(types)).sort();
    super(`This document holds blocks this editor cannot read: ${sorted.join(', ')}.`);
    this.types = sorted;
  }
}
