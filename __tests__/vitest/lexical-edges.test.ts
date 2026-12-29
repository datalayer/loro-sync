/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { HeadingNode } from '@lexical/rich-text';
import {
  $createParagraphNode,
  $createTextNode,
  $getRoot,
  $isElementNode,
  createEditor,
  type Klass,
  type LexicalEditor,
  type LexicalNode,
} from 'lexical';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { joinRoom, type Room } from '../../src';
import {
  bindEditor,
  createBinding,
  UnreadableDocumentError,
  type Binding,
} from '../../src/lexical';
import { startRelayServer, type RelayServer } from '../../src/server';

const INITIAL = JSON.stringify({
  root: {
    children: [
      {
        children: [
          { detail: 0, format: 0, mode: 'normal', style: '', text: 'Title', type: 'text', version: 1 },
        ],
        direction: null,
        format: '',
        indent: 0,
        type: 'heading',
        version: 1,
        tag: 'h1',
      },
    ],
    direction: null,
    format: '',
    indent: 0,
    type: 'root',
    version: 1,
  },
});

const textOf = (editor: LexicalEditor): string[] =>
  editor.getEditorState().read(() =>
    $getRoot()
      .getChildren()
      .map((child) => `${child.getType()}:${child.getTextContent()}`),
  );

describe('the Lexical binding at the edges of a document room', () => {
  let server: RelayServer;
  const rooms: Room[] = [];
  const cleanups: Array<() => void> = [];

  const open = async (
    id: string,
    name: string,
    options: {
      nodes?: Array<Klass<LexicalNode>>;
      bootstrap?: boolean;
      bindAfterSync?: boolean;
      waitForInitialization?: boolean;
    } = {},
  ) => {
    const room = joinRoom({
      url: server.url,
      kind: 'document',
      id,
      user: { id: `u-${name}`, name, color: '#123456' },
      presenceThrottleMs: 0,
    });
    rooms.push(room);
    if (options.bindAfterSync) {
      await room.whenSynced();
    }
    const editor = createEditor({
      nodes: options.nodes ?? [HeadingNode],
      onError: (error) => {
        throw error;
      },
    });
    const binding: Binding = createBinding(editor, room);
    const errors: UnreadableDocumentError[] = [];
    let initialized = false;
    cleanups.push(
      bindEditor(editor, room, binding, {
        shouldBootstrap: options.bootstrap === true,
        initialEditorState: options.bootstrap ? INITIAL : undefined,
        onInitialization: () => {
          initialized = true;
        },
        onError: (error) => {
          errors.push(error);
        },
      }),
    );
    await room.whenSynced();
    if (options.waitForInitialization !== false) {
      await vi.waitFor(() => expect(initialized).toBe(true));
    }
    return { room, editor, binding, errors, isInitialized: () => initialized };
  };

  /** What the server's room has taken from one peer. */
  const opsFrom = (id: string, peerId: string): number => {
    const vv = server.relay.getRoom('document', id)!.doc.oplogVersion().toJSON() as Map<string, number>;
    return vv.get(peerId) ?? 0;
  };

  beforeAll(async () => {
    server = await startRelayServer({ port: 0, host: '127.0.0.1' });
  });

  afterEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()!();
    }
    while (rooms.length > 0) {
      rooms.pop()!.close();
    }
  });

  afterAll(async () => {
    await server.close();
  });

  for (const late of [false, true]) {
    it(`refuses a document holding a block type it has no node for, names it, and sends nothing (${late ? 'bound after sync' : 'bound before sync'})`, async () => {
      const id = `doc-unknown-${late}`;
      const a = await open(id, 'Ada', { bootstrap: true });
      await vi.waitFor(() =>
        expect(server.relay.getRoom('document', id)!.doc.getTree('document').nodes().length).toBeGreaterThanOrEqual(3),
      );

      // No HeadingNode in this editor.
      const b = await open(id, 'Grace', {
        nodes: [],
        bindAfterSync: late,
        waitForInitialization: false,
      });
      await vi.waitFor(() => expect(b.errors).toHaveLength(1));
      const [error] = b.errors;
      expect(error).toBeInstanceOf(UnreadableDocumentError);
      expect(error.name).toBe('UnreadableDocumentError');
      expect(error.code).toBe('unreadable_document');
      expect(error.fatal).toBe(true);
      expect(error.types).toEqual(['heading']);
      expect(error.message).toBe('This document holds blocks this editor cannot read: heading.');
      // Not told it holds the document; no page to type into.
      expect(b.isInitialized()).toBe(false);
      expect(b.editor.isEditable()).toBe(false);
      expect(b.binding.failure).toBe(error);

      // Whatever is done to that editor stays in it.
      const before = opsFrom(id, b.room.peerId);
      b.editor.update(
        () => {
          const paragraph = $createParagraphNode();
          paragraph.append($createTextNode('Lost.'));
          $getRoot().append(paragraph);
        },
        { discrete: true },
      );
      // And the room goes on: an edit from Ada still lands on the server, not in B.
      a.editor.update(() => {
        const paragraph = $createParagraphNode();
        paragraph.append($createTextNode('From Ada.'));
        $getRoot().append(paragraph);
      });
      await vi.waitFor(() =>
        expect(server.relay.getRoom('document', id)!.doc.getTree('document').nodes().length).toBeGreaterThanOrEqual(5),
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(opsFrom(id, b.room.peerId)).toBe(before);
      expect(b.errors).toHaveLength(1);
      expect(textOf(a.editor)).toEqual(['heading:Title', 'paragraph:From Ada.']);
    });
  }

  it('sends the first paragraph typed in an empty room to the other peer', async () => {
    const a = await open('doc-empty', 'Ada');
    const b = await open('doc-empty', 'Grace');
    // The placeholder each pane got to type into.
    expect(textOf(a.editor)).toEqual(['paragraph:']);

    a.editor.update(
      () => {
        const paragraph = $getRoot().getFirstChildOrThrow();
        if ($isElementNode(paragraph)) {
          paragraph.append($createTextNode('H'));
        }
      },
      { discrete: true },
    );
    a.editor.update(
      () => {
        const paragraph = $getRoot().getFirstChildOrThrow();
        if ($isElementNode(paragraph)) {
          paragraph.getFirstChildOrThrow().setTextContent('Hello');
        }
      },
      { discrete: true },
    );
    await vi.waitFor(() => expect(textOf(b.editor)).toEqual(['paragraph:Hello']));
    const serverTree = server.relay.getRoom('document', 'doc-empty')!.doc.getTree('document');
    expect(serverTree.roots()).toHaveLength(1);
    expect(a.errors).toEqual([]);
    expect(b.errors).toEqual([]);

    // And back.
    b.editor.update(() => {
      const paragraph = $createParagraphNode();
      paragraph.append($createTextNode('Hi.'));
      $getRoot().append(paragraph);
    });
    await vi.waitFor(() => expect(textOf(a.editor)).toEqual(['paragraph:Hello', 'paragraph:Hi.']));
  });
});
