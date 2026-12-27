/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A document room: two Lexical editors side by side, each its own peer, with
 * the carets and selections of the other. The editor is plain Lexical; what
 * is shown is the binding of `@datalayer/loro-sync/lexical`.
 */

import type { JSX } from 'react';
import { LexicalComposer } from '@lexical/react/LexicalComposer';
import { ContentEditable } from '@lexical/react/LexicalContentEditable';
import { LexicalErrorBoundary } from '@lexical/react/LexicalErrorBoundary';
import { RichTextPlugin } from '@lexical/react/LexicalRichTextPlugin';
import { HeadingNode, QuoteNode } from '@lexical/rich-text';
import { ListItemNode, ListNode } from '@lexical/list';
import { LinkNode } from '@lexical/link';
import { Box } from '@datalayer/primer-addons';
import { LoroCollaborationPlugin } from '@datalayer/loro-sync/lexical';
import { RoomPane } from './RoomPane';
import { PEOPLE, type PlaygroundSettings } from './settings';

/**
 * What the room starts with when it is empty. Only the first pane offers it:
 * two panes seeding the same empty room would each write the paragraph.
 */
const SEED = JSON.stringify({
  root: {
    type: 'root',
    format: '',
    indent: 0,
    version: 1,
    direction: 'ltr',
    children: [
      {
        type: 'paragraph',
        format: '',
        indent: 0,
        version: 1,
        direction: 'ltr',
        textFormat: 0,
        textStyle: '',
        children: [
          {
            type: 'text',
            text: 'Type here. The other pane is the same document, over Loro.',
            format: 0,
            style: '',
            mode: 'normal',
            detail: 0,
            version: 1,
          },
        ],
      },
    ],
  },
});

const NODES = [HeadingNode, QuoteNode, ListNode, ListItemNode, LinkNode];

export function DocumentExample({ settings }: { settings: PlaygroundSettings }): JSX.Element {
  return (
    <Box style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
      {PEOPLE.slice(0, settings.panes).map((person, index) => (
        <RoomPane
          key={person.id}
          kind="document"
          settings={settings}
          person={person}
          detail={(collaborator) =>
            collaborator.selection
              ? collaborator.selection.anchor === collaborator.selection.focus
                ? 'has a caret in the document'
                : 'has a selection in the document'
              : undefined
          }
        >
          {(room) => (
            <LexicalComposer
              initialConfig={{
                namespace: `loro-sync-playground-${person.id}`,
                nodes: NODES,
                // The room says what the editor holds.
                editorState: null,
                onError: (error) => {
                  throw error;
                },
              }}
            >
              <RichTextPlugin
                contentEditable={
                  <ContentEditable
                    aria-label={`Document, as ${person.name}`}
                    style={{ minHeight: 240, outline: 'none', padding: 8 }}
                  />
                }
                ErrorBoundary={LexicalErrorBoundary}
              />
              <LoroCollaborationPlugin
                room={room}
                shouldBootstrap={index === 0}
                initialEditorState={index === 0 ? SEED : undefined}
              />
            </LexicalComposer>
          )}
        </RoomPane>
      ))}
    </Box>
  );
}

export default DocumentExample;
