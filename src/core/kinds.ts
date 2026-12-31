/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The kinds of rooms, and where each keeps its content in the Loro document.
 * The names are shared with the Python package: a room written by one side
 * is read by the other.
 */

import type { LoroDoc } from 'loro-crdt';

export const KINDS = ['document', 'deck', 'spreadsheet', 'notebook', 'board'] as const;

export type Kind = (typeof KINDS)[number];

export function isKind(value: unknown): value is Kind {
  return typeof value === 'string' && (KINDS as readonly string[]).includes(value);
}

/** The schema version every room carries in its `meta` map. */
export const SCHEMA_VERSION = 1;

/** The root map every room has: `{kind, schema}`. */
export const META_CONTAINER = 'meta';

/** A document: one LoroTree, one node per Lexical node. */
export const DOCUMENT_TREE = 'document';

/** A deck: a LoroTree of slides and a LoroMap of components. */
export const DECK_TREE = 'deck';
export const DECK_COMPONENTS = 'components';

/** A board: one LoroTree, the board, its columns, their cards. */
export const BOARD_TREE = 'board';

/**
 * A key a room server may add to `meta`, a counter: it writes it to give a
 * history with many concurrent heads a single one. It says nothing about the
 * content.
 */
export const META_JOIN = 'join';

/** The origin of the server's commit that joins the heads of a room. Undo managers exclude the `sync-` prefix. */
export const JOIN_ORIGIN = 'sync-join';

export type RoomMeta = { kind: Kind; schema: number };

/** What the room says it is, or null when it does not say yet. */
export function readMeta(doc: LoroDoc): RoomMeta | null {
  const meta = doc.getMap(META_CONTAINER);
  const kind = meta.get('kind');
  if (!isKind(kind)) {
    return null;
  }
  const schema = meta.get('schema');
  return { kind, schema: typeof schema === 'number' ? schema : SCHEMA_VERSION };
}

/**
 * Write the room's `meta`. The server does this when it creates a room; a
 * client never does, so two clients joining an empty room do not both write it.
 */
export function writeMeta(doc: LoroDoc, kind: Kind): void {
  const meta = doc.getMap(META_CONTAINER);
  meta.set('kind', kind);
  meta.set('schema', SCHEMA_VERSION);
}
