/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { HeadingNode } from '@lexical/rich-text';
import {
  $createParagraphNode,
  $createTextNode,
  $getRoot,
  $isTextNode,
  createEditor,
  type LexicalEditor,
} from 'lexical';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { joinRoom, type Room } from '../../src';
import {
  bindEditor,
  createBinding,
  decodeDocumentPoint,
  encodeDocumentPoint,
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
      {
        children: [
          { detail: 0, format: 0, mode: 'normal', style: '', text: 'First paragraph.', type: 'text', version: 1 },
        ],
        direction: null,
        format: '',
        indent: 0,
        type: 'paragraph',
        version: 1,
        textFormat: 0,
        textStyle: '',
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

describe('the Lexical binding over a document room', () => {
  let server: RelayServer;
  const rooms: Room[] = [];
  const cleanups: Array<() => void> = [];

  const open = async (
    id: string,
    name: string,
    options: { bootstrap?: boolean; bindAfterSync?: boolean } = {},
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
    // No root element: the editor runs without a DOM, as it does behind a skeleton.
    const editor = createEditor({
      nodes: [HeadingNode],
      onError: (error) => {
        throw error;
      },
    });
    const binding: Binding = createBinding(editor, room);
    let initialized = false;
    cleanups.push(
      bindEditor(editor, room, binding, {
        shouldBootstrap: options.bootstrap === true,
        initialEditorState: options.bootstrap ? INITIAL : undefined,
        onInitialization: () => {
          initialized = true;
        },
      }),
    );
    await room.whenSynced();
    await vi.waitFor(() => expect(initialized).toBe(true));
    return { room, editor, binding };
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

  it('seeds an empty room, in the tree named document, and a second editor receives it', async () => {
    const a = await open('doc-seed', 'Ada', { bootstrap: true });
    await vi.waitFor(() => expect(textOf(a.editor)).toEqual(['heading:Title', 'paragraph:First paragraph.']));
    const serverDoc = server.relay.getRoom('document', 'doc-seed')!.doc;
    await vi.waitFor(() => expect(serverDoc.getTree('document').roots()).toHaveLength(1));
    // Nothing is written to the old names.
    expect(Object.keys(serverDoc.toJSON()).sort()).toEqual(['document', 'meta']);
    const root = serverDoc.getTree('document').roots()[0];
    expect(root.data.get('elementType')).toBe('root');
    await vi.waitFor(() =>
      expect(root.children()!.map((child) => child.data.get('elementType'))).toEqual([
        'heading',
        'paragraph',
      ]),
    );

    const b = await open('doc-seed', 'Grace', { bootstrap: true });
    await vi.waitFor(() => expect(textOf(b.editor)).toEqual(['heading:Title', 'paragraph:First paragraph.']));
    // The second editor seeded nothing: still one root.
    expect(serverDoc.getTree('document').roots()).toHaveLength(1);
  });

  it('carries edits both ways', async () => {
    const a = await open('doc-edit', 'Ada', { bootstrap: true });
    const b = await open('doc-edit', 'Grace');
    await vi.waitFor(() => expect(textOf(b.editor)).toEqual(['heading:Title', 'paragraph:First paragraph.']));

    a.editor.update(() => {
      const paragraph = $createParagraphNode();
      paragraph.append($createTextNode('From Ada.'));
      $getRoot().append(paragraph);
    });
    await vi.waitFor(() =>
      expect(textOf(b.editor)).toEqual(['heading:Title', 'paragraph:First paragraph.', 'paragraph:From Ada.']),
    );

    b.editor.update(() => {
      const text = $getRoot().getFirstChildOrThrow().getFirstChild();
      if ($isTextNode(text)) {
        text.setTextContent('Title, edited by Grace');
      }
    });
    await vi.waitFor(() => expect(textOf(a.editor)[0]).toBe('heading:Title, edited by Grace'));

    b.editor.update(() => {
      $getRoot().getLastChildOrThrow().remove();
    });
    await vi.waitFor(() =>
      expect(textOf(a.editor)).toEqual(['heading:Title, edited by Grace', 'paragraph:First paragraph.']),
    );
  });

  it('an editor bound to a room that already synced reads the document it holds', async () => {
    const a = await open('doc-late', 'Ada', { bootstrap: true });
    await vi.waitFor(() =>
      expect(server.relay.getRoom('document', 'doc-late')!.doc.getTree('document').nodes().length).toBeGreaterThan(3),
    );
    const late = await open('doc-late', 'Grace', { bindAfterSync: true });
    expect(textOf(late.editor)).toEqual(['heading:Title', 'paragraph:First paragraph.']);
    // And it is a live binding, both ways.
    late.editor.update(() => {
      const paragraph = $createParagraphNode();
      paragraph.append($createTextNode('Late.'));
      $getRoot().append(paragraph);
    });
    await vi.waitFor(() => expect(textOf(a.editor)[2]).toBe('paragraph:Late.'));
    a.editor.update(() => {
      $getRoot().getFirstChildOrThrow().remove();
    });
    await vi.waitFor(() => expect(textOf(late.editor)).toEqual(['paragraph:First paragraph.', 'paragraph:Late.']));
  });

  it('publishes the selection as two points the other peer resolves to its own nodes', async () => {
    const a = await open('doc-cursor', 'Ada', { bootstrap: true });
    const b = await open('doc-cursor', 'Grace');
    await vi.waitFor(() => expect(textOf(b.editor)).toHaveLength(2));

    a.editor.update(() => {
      const text = $getRoot().getLastChildOrThrow().getFirstChild();
      if ($isTextNode(text)) {
        text.select(2, 7);
      }
    });
    await vi.waitFor(() => expect(b.room.presence.peers()[0]?.selection).toBeTruthy());
    const [ada] = b.room.presence.peers();
    expect(ada).toMatchObject({ id: 'u-Ada', name: 'Ada', color: '#123456', focused: true });
    const selection = ada.selection!;
    expect(typeof selection.anchor).toBe('string');
    expect(typeof selection.focus).toBe('string');
    const anchor = decodeDocumentPoint(selection.anchor)!;
    const focus = decodeDocumentPoint(selection.focus)!;
    expect([anchor.offset, focus.offset]).toEqual([2, 7]);
    expect(anchor.pointType).toBe('text');
    // The point names a tree node, which B maps to its own Lexical node.
    const key = b.binding.nodeMapper.getLexicalKeyByLoroId(anchor.treeId);
    expect(key).toBeTruthy();
    const text = b.editor.getEditorState().read(() => b.editor.getEditorState()._nodeMap.get(key!)!.getTextContent());
    expect(text).toBe('First paragraph.');
    expect(decodeDocumentPoint(encodeDocumentPoint(anchor))).toEqual(anchor);
    expect(decodeDocumentPoint('not base64 json')).toBeNull();
  });
});
