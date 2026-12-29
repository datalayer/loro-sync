/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The Lexical binding: a Lexical editor over a document room. The room, the
 * presence and the protocol are the package root's; nothing here opens a
 * socket of its own.
 */

export {
  LoroCollaborationPlugin,
  type LoroCollaborationPluginProps,
} from './LexicalCollaborationPlugin';
export {
  CollaborationContext,
  useCollaborationContext,
  type CollaborationContextType,
} from './LexicalCollaborationContext';
export {
  CONNECTED_COMMAND,
  TOGGLE_CONNECT_COMMAND,
  createUndoManager,
  type DocumentRoom,
} from './State';
export {
  createBinding,
  flushPendingCommit,
  scheduleAsyncCommit,
  setupLoroDebugging,
  addDebugPanel,
  logTreeStructure,
  verifyTreeStructure,
  type Binding,
  type ClientID,
  type ExcludedProperties,
} from './Bindings';
export {
  bindEditor,
  useCollaboration,
  useFocusTracking,
  useHistory,
  type BindEditorOptions,
  type CursorsContainerRef,
} from './useCollaboration';
export {
  decodeDocumentPoint,
  encodeDocumentPoint,
  syncCursorPositions,
  type CollabCursor,
  type CursorSelection,
  type DocumentPoint,
  type SyncCursorPositionsFn,
  type SyncCursorPositionsOptions,
} from './sync/SyncCursors';
export {
  INITIAL_LEXICAL_JSON,
  initializeLoroDocWithLexicalContent,
  isLoroDocumentEmpty,
  shouldInitializeLoroDoc,
} from './utils/InitialContent';
export { lexicalToLoroTree } from './utils/LexicalToLoro';
export { UnreadableDocumentError } from './UnreadableDocumentError';
export { DEFAULT_TREE_NAME, getLoroTree } from './utils/Utils';
