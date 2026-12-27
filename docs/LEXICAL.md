# Lexical: `@datalayer/loro-sync/lexical`

A Lexical editor over a `document` room: content, undo and redo, and the
carets and selections of the others. The binding opens no socket of its
own: it takes a `Room`.

```tsx
import { LoroCollaborationPlugin } from '@datalayer/loro-sync/lexical';
import { useRoom, useCollaborators } from '@datalayer/loro-sync/react';

function Editor({ id, user, token }) {
  const { room } = useRoom({ url, kind: 'document', id, token, user });
  const collaborators = useCollaborators(room);
  return (
    <LexicalComposer initialConfig={{ namespace: 'doc', nodes, editorState: null, onError }}>
      <RichTextPlugin contentEditable={<ContentEditable />} ErrorBoundary={LexicalErrorBoundary} />
      <LoroCollaborationPlugin room={room} shouldBootstrap initialEditorState={seed} />
    </LexicalComposer>
  );
}
```

`editorState: null` matters: the room says what the editor holds.

## `LoroCollaborationPlugin`

| Prop | |
| --- | --- |
| `room` | A document room the host joined; the host closes it. |
| `roomOptions` | Or `joinRoom` options without `kind`: the plugin joins on mount and closes on unmount. Ignored when `room` is given. |
| `shouldBootstrap` | Seed an empty room with `initialEditorState` once it synced. A read-only peer seeds nothing. |
| `initialEditorState` | A serialized editor state (preferred), an `EditorState`, or a function. |
| `cursorsContainerRef` | Where the cursors overlay is mounted. Default: `document.body`. |
| `excludedProperties` | Node properties not to sync. |
| `syncCursorPositionsFn` | Replace how the others' selections are painted. |
| `onInitialization(true)` | The room synced and the editor holds the document. |
| `onRoom(room \| null)` | The room the plugin is bound to. |
| `onCollaboratorsChange(collaborators)` | Who else is in the room, at each presence change. |

When the room is read-only the plugin makes the editor non-editable, and
editable again if the access becomes `update`.

The plugin can be bound to a room that already synced: it reads the
document the room holds, then follows it.

## Context

`useCollaborationContext()` gives `{isCollabActive, name, color, clientID,
room}`: the local collaborator as the room's presence has it. `clientID` is
the peer id as a decimal string.

## Without React

```ts
import { bindEditor, createBinding } from '@datalayer/loro-sync/lexical';

const binding = createBinding(editor, room);
const unbind = bindEditor(editor, room, binding, { shouldBootstrap: false });
```

## Selections

A document's presence selection is `{anchor, focus}`, two base64 strings.
Each decodes (`decodeDocumentPoint`) to `{treeId, offset, pointType}`: the
tree node the point is in, the offset inside it, and whether it is a text or
an element point. Tree ids are the same for every peer; Lexical node keys
are local to an editor and never travel. A caret is `anchor === focus`.

These are not `Cursor.encode()` bytes of Loro: a Lexical text node's text is
part of its node data, not a `LoroText`, so there is no container a Loro
cursor could point into.

The local caret is the browser's own; only the others are painted.

## Seeding from outside an editor

`initializeLoroDocWithLexicalContent(doc, lexicalJson?)` and
`lexicalToLoroTree(json, tree)` write Lexical JSON into the `document` tree:
what a server does for a new room. Never from two clients of one room.

## Commands

`CONNECTED_COMMAND` is dispatched with the connection state;
`TOGGLE_CONNECT_COMMAND` connects or disconnects the room. `UNDO_COMMAND`
and `REDO_COMMAND` go through a Loro `UndoManager` that only undoes local
changes.
