/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import type {JSX} from 'react';
import {useEffect, useMemo, useState} from 'react';
import type {LexicalEditor} from 'lexical';
import type {InitialEditorStateType} from '@lexical/react/LexicalComposer';
import {useLexicalComposerContext} from '@lexical/react/LexicalComposerContext';
import type {Collaborator, DocumentSelection} from '../core/presence';
import type {JoinRoomOptions} from '../core/room';
import {useRoom} from '../react';
import {type CollaborationContextType, useCollaborationContext} from './LexicalCollaborationContext';
import type {DocumentRoom} from './State';
import {
  type CursorsContainerRef,
  useCollaboration,
  useFocusTracking,
  useHistory,
} from './useCollaboration';
import type {SyncCursorPositionsFn} from './sync/SyncCursors';
import {type Binding, createBinding, type ExcludedProperties} from './Bindings';
import type {UnreadableDocumentError} from './UnreadableDocumentError';

export type LoroCollaborationPluginProps = {
  /**
   * A document room the host joined: the host closes it. Use this when the
   * host also shows who is in the room, or opens the room before the editor.
   */
  room?: DocumentRoom | null;
  /**
   * Or what to join: the plugin joins the room when it mounts and closes it
   * when it unmounts. Ignored when `room` is given.
   */
  roomOptions?: Omit<JoinRoomOptions<'document'>, 'kind'>;
  /** Seed an empty room with `initialEditorState` once it synced. */
  shouldBootstrap: boolean;
  initialEditorState?: InitialEditorStateType;
  cursorsContainerRef?: CursorsContainerRef;
  excludedProperties?: ExcludedProperties;
  syncCursorPositionsFn?: SyncCursorPositionsFn;
  /** Called once the room synced and the editor holds the document. */
  onInitialization?: (isInitialized: boolean) => void;
  /**
   * Told once when the binding stops for good, the room holding blocks this
   * editor cannot read (`error.types`): the editor is left read-only, sends
   * nothing, and is never initialized. Show `error.message` in its place.
   * Keep it stable.
   */
  onError?: (error: UnreadableDocumentError) => void;
  /** Told the room the plugin is bound to, and null when it leaves it. */
  onRoom?: (room: DocumentRoom | null) => void;
  /** Told who else is in the room, each time presence changes. */
  onCollaboratorsChange?: (collaborators: Array<Collaborator<DocumentSelection>>) => void;
};

/**
 * Collaborative editing for a Lexical editor over a document room: content,
 * undo, the carets and selections of the others. It shows no list of people:
 * that is the host's, from `onCollaboratorsChange` or the `./react` hooks.
 */
export function LoroCollaborationPlugin({
  room: givenRoom,
  roomOptions,
  shouldBootstrap,
  initialEditorState,
  cursorsContainerRef,
  excludedProperties,
  syncCursorPositionsFn,
  onInitialization,
  onError,
  onRoom,
  onCollaboratorsChange,
}: LoroCollaborationPluginProps): JSX.Element {
  const [editor] = useLexicalComposerContext();
  const collabContext = useCollaborationContext();

  // Joined here only when the host gave no room.
  const joined = useRoom<'document'>(
    givenRoom || !roomOptions ? null : {...roomOptions, kind: 'document'},
  );
  const room = givenRoom ?? joined.room;

  useEffect(() => {
    if (!room) {
      return;
    }
    const user = room.presence.getUser();
    collabContext.isCollabActive = true;
    collabContext.room = room;
    collabContext.clientID = room.peerId;
    collabContext.name = user.name;
    collabContext.color = user.color;
    onRoom?.(room);
    return () => {
      // Only the top level editor's plugin turns collaboration off: a nested
      // editor (an image caption) unmounts without affecting it.
      if (editor._parentEditor == null) {
        collabContext.isCollabActive = false;
        collabContext.room = null;
      }
      onRoom?.(null);
    };
  }, [collabContext, editor, onRoom, room]);

  // One binding per editor and room.
  const binding = useMemo(
    () => (room ? createBinding(editor, room, excludedProperties) : null),
    [editor, room, excludedProperties],
  );

  // A read-only room: the editor does not take input.
  const [readOnly, setReadOnly] = useState(false);
  useEffect(() => {
    if (!room) {
      return;
    }
    setReadOnly(room.readOnly);
    return room.on('readOnly', setReadOnly);
  }, [room]);
  useEffect(() => {
    if (!readOnly || !editor.isEditable()) {
      return;
    }
    editor.setEditable(false);
    // Given back when the access becomes `update` again.
    return () => editor.setEditable(true);
  }, [editor, readOnly]);

  if (!room || !binding) {
    return <></>;
  }

  return (
    <LoroCollaborationBinding
      binding={binding}
      collabContext={collabContext}
      cursorsContainerRef={cursorsContainerRef}
      editor={editor}
      initialEditorState={initialEditorState}
      room={room}
      shouldBootstrap={shouldBootstrap}
      syncCursorPositionsFn={syncCursorPositionsFn}
      onInitialization={onInitialization}
      onError={onError}
      onCollaboratorsChange={onCollaboratorsChange}
    />
  );
}

function LoroCollaborationBinding({
  editor,
  room,
  shouldBootstrap,
  cursorsContainerRef,
  initialEditorState,
  collabContext,
  binding,
  syncCursorPositionsFn,
  onInitialization,
  onError,
  onCollaboratorsChange,
}: {
  editor: LexicalEditor;
  room: DocumentRoom;
  shouldBootstrap: boolean;
  binding: Binding;
  cursorsContainerRef?: CursorsContainerRef;
  initialEditorState?: InitialEditorStateType;
  collabContext: CollaborationContextType;
  syncCursorPositionsFn?: SyncCursorPositionsFn;
  onInitialization?: (isInitialized: boolean) => void;
  onError?: (error: UnreadableDocumentError) => void;
  onCollaboratorsChange?: (collaborators: Array<Collaborator<DocumentSelection>>) => void;
}) {
  const cursorsElement = useCollaboration(
    editor,
    room,
    shouldBootstrap,
    binding,
    cursorsContainerRef,
    initialEditorState,
    syncCursorPositionsFn,
    onInitialization,
    onError,
  );

  collabContext.clientID = binding.clientID;

  useHistory(editor, binding);
  useFocusTracking(editor, room);

  useEffect(() => {
    if (!onCollaboratorsChange) {
      return;
    }
    const tell = () => onCollaboratorsChange(room.presence.peers());
    tell();
    return room.presence.subscribe(tell);
  }, [onCollaboratorsChange, room]);

  return cursorsElement;
}
