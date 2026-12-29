/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import * as React from 'react';
import type {JSX} from 'react';
import {useCallback, useEffect, useMemo} from 'react';
import {createPortal} from 'react-dom';
import type {LexicalEditor} from 'lexical';
import {mergeRegister} from '@lexical/utils';
import {
  BLUR_COMMAND,
  CAN_REDO_COMMAND,
  CAN_UNDO_COMMAND,
  COMMAND_PRIORITY_EDITOR,
  $createParagraphNode,
  FOCUS_COMMAND,
  $getNodeByKey,
  $getRoot,
  HISTORY_MERGE_TAG,
  $parseSerializedNode,
  REDO_COMMAND,
  $setSelection,
  SKIP_COLLAB_TAG,
  UNDO_COMMAND,
} from 'lexical';
import type {InitialEditorStateType} from '@lexical/react/LexicalComposer';
import type {ContainerID, LoroEventBatch} from 'loro-crdt';
import type {DocumentRoom} from './State';
import {
  CONNECTED_COMMAND,
  createUndoManager,
  TOGGLE_CONNECT_COMMAND,
} from './State';
import type { Binding } from './Bindings';
import { syncLexicalToLoro } from './sync/SyncLexicalToLoro';
import { syncLoroToLexical } from './sync/SyncLoroToLexical';
import { syncCursorPositions, type SyncCursorPositionsFn } from './sync/SyncCursors';
import { debugLog } from './Debug';
import type { UnreadableDocumentError } from './UnreadableDocumentError';

export type CursorsContainerRef = React.MutableRefObject<HTMLElement | null>;

export type BindEditorOptions = {
  /** Seed an empty room with `initialEditorState` once it synced. */
  shouldBootstrap: boolean;
  initialEditorState?: InitialEditorStateType;
  syncCursorPositionsFn?: SyncCursorPositionsFn;
  /** Called once the room synced and the editor holds the document. */
  onInitialization?: (isInitialized: boolean) => void;
  /**
   * Told once, when the binding stops for good: the room holds blocks this
   * editor cannot read. The editor is then left read-only and empty, nothing
   * is sent to the room, and `onInitialization` is not called: the host shows
   * the error in place of the editor.
   */
  onError?: (error: UnreadableDocumentError) => void;
};

/**
 * Bind an editor to a document room: what the room holds goes into the
 * editor, what the editor changes goes into the room, and the selections of
 * the others are painted. No React here; the plugin calls it from an effect.
 * Returns what undoes it. The room is neither connected nor closed here: it
 * is its owner's.
 */
export function bindEditor(
  editor: LexicalEditor,
  room: DocumentRoom,
  binding: Binding,
  options: BindEditorOptions,
): () => void {
  const {
    shouldBootstrap,
    initialEditorState,
    syncCursorPositionsFn = syncCursorPositions,
    onInitialization,
    onError,
  } = options;

  // Nothing local reaches Loro before the room has said what it holds.
  // Lexical commits its initial state — a root and an empty paragraph — as
  // soon as the editor mounts; propagating that before the snapshot minted
  // a second root in the shared tree, and whatever this pane then wrote
  // under it could never be placed by the other peer. Once the snapshot is
  // in, that pre-sync content gives way to the document.
  let hasSynced = false;

  const onLoroUpdates = (eventBatch: LoroEventBatch) => {
    // The binding commits with the peer id as origin: those are the editor's
    // own changes, already in it. Everything else goes to the editor.
    if (eventBatch.origin !== binding.doc.peerIdStr) {
      syncLoroToLexical(binding, room, eventBatch, false, syncCursorPositionsFn);
    }
  };

  // The room holds what this editor cannot read: stop reading it, send
  // nothing to it, take no input, and say why.
  let unsubscribeDoc: (() => void) | null = null;
  let removeListener: (() => void) | null = null;
  let stopped = false;
  const stop = (failure: UnreadableDocumentError) => {
    if (stopped) {
      return;
    }
    stopped = true;
    unsubscribeDoc?.();
    unsubscribeDoc = null;
    removeListener?.();
    removeListener = null;
    editor.setEditable(false);
    onError?.(failure);
  };
  binding.onFailure = stop;

  // A room that synced before the editor was bound holds a document no
  // event will ever tell: read it once, as the events of its import would have.
  if (binding.tree.roots().length > 0) {
    replayDocument(binding, room, syncCursorPositionsFn);
  }
  // A binding bound again after it stopped (an effect run twice) says so again.
  if (binding.failure) {
    stop(binding.failure);
  } else {
    unsubscribeDoc = binding.doc.subscribe(onLoroUpdates);
  }

  const onSynced = (isSynced: boolean) => {
    if (!isSynced || hasSynced || binding.failure) {
      return;
    }
    hasSynced = true;
    dropUnsyncedContent(editor, binding, initialEditorState);
    debugLog('[SEED-DEBUG] onSynced: shouldBootstrap=', shouldBootstrap, 'readOnly=', room.readOnly);
    // A read-only peer seeds nothing: the server would refuse it.
    if (shouldBootstrap && !room.readOnly) {
      initializeEditor(editor, initialEditorState);
    }
    onInitialization?.(true);
  };

  const offStatus = room.on('status', (status) => {
    editor.dispatchCommand(CONNECTED_COMMAND, status === 'connected');
  });
  const offSynced = room.on('synced', onSynced);
  const offPresence = room.presence.subscribe(() => {
    syncCursorPositionsFn(binding, room);
  });

  room.presence.setLocal({
    focused:
      typeof document !== 'undefined' && document.activeElement === editor.getRootElement(),
  });

  // Lexical only includes a node type in `update.mutatedNodes` when that type
  // has at least one registered mutation listener. Our Lexical→Loro sync
  // relies entirely on `mutatedNodes`, so any node type without a listener is
  // invisible to collaboration. In particular, the bootstrap seed runs before
  // other plugins mount and register their own mutation listeners, so its
  // commits produced an empty `mutatedNodes` and never propagated to peers.
  // Register a no-op mutation listener for every node type registered on this
  // editor so `mutatedNodes` is always fully populated.
  const mutationListenerCleanups: Array<() => void> = [];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const registeredNodes = (editor as any)._nodes as
    | Map<string, {klass: any}>
    | undefined;
  if (registeredNodes) {
    registeredNodes.forEach((registered) => {
      if (registered && registered.klass) {
        mutationListenerCleanups.push(
          // eslint-disable-next-line @typescript-eslint/no-empty-function
          editor.registerMutationListener(registered.klass, () => {}, {
            skipInitialization: true,
          }),
        );
      }
    });
  }

  if (!binding.failure) {
    removeListener = editor.registerUpdateListener((update) => {
      if (hasSynced && !binding.failure && update.tags.has(SKIP_COLLAB_TAG) === false) {
        syncLexicalToLoro(binding, room, update);
      }
    });
  }

  // Already synced: the room will not say so again.
  if (room.synced) {
    onSynced(true);
  }

  return () => {
    offStatus();
    offSynced();
    offPresence();
    unsubscribeDoc?.();
    removeListener?.();
    binding.onFailure = undefined;
    mutationListenerCleanups.forEach((cleanup) => cleanup());
  };
}

/**
 * Give the editor the document as it is now, in the shape of the events an
 * import of it would have produced: the tree first, then the data of its nodes.
 */
function replayDocument(
  binding: Binding,
  room: DocumentRoom,
  syncCursorPositionsFn: SyncCursorPositionsFn,
): void {
  const doc = binding.doc;
  const treeId = binding.tree.id;
  const diffs = doc.diff([], doc.frontiers(), false);
  const events: Array<{target: ContainerID; diff: unknown; path: unknown[]}> = [];
  for (const [target, diff] of diffs) {
    if (target === treeId) {
      events.unshift({target, diff, path: []});
    } else if (!target.startsWith('cid:root-')) {
      // The data of a tree node; the room's other root containers are not Lexical's.
      events.push({target, diff, path: []});
    }
  }
  if (events.length === 0) {
    return;
  }
  syncLoroToLexical(
    binding,
    room,
    {by: 'import', events} as unknown as LoroEventBatch,
    false,
    syncCursorPositionsFn,
  );
}

export function useCollaboration(
  editor: LexicalEditor,
  room: DocumentRoom,
  shouldBootstrap: boolean,
  binding: Binding,
  cursorsContainerRef?: CursorsContainerRef,
  initialEditorState?: InitialEditorStateType,
  syncCursorPositionsFn: SyncCursorPositionsFn = syncCursorPositions,
  onInitialization?: (isInitialized: boolean) => void,
  onError?: (error: UnreadableDocumentError) => void,
): JSX.Element {
  useEffect(
    () =>
      bindEditor(editor, room, binding, {
        shouldBootstrap,
        initialEditorState,
        syncCursorPositionsFn,
        onInitialization,
        onError,
      }),
    [
      binding,
      editor,
      initialEditorState,
      room,
      shouldBootstrap,
      syncCursorPositionsFn,
      onInitialization,
      onError,
    ],
  );

  const cursorsContainer = useMemo(() => {
    const ref = (element: null | HTMLElement) => {
      binding.cursorsContainer = element;
    };

    return createPortal(
      <div ref={ref} style={{
        position: 'fixed',
        top: 0,
        left: 0,
        width: '100vw',
        height: '100vh',
        pointerEvents: 'none',
        zIndex: 1000,
        overflow: 'visible',
      }} />,
      (cursorsContainerRef && cursorsContainerRef.current) || document.body,
    );
  }, [binding, cursorsContainerRef]);

  const connect = useCallback(() => room.connect(), [room]);
  const disconnect = useCallback(() => room.disconnect(), [room]);

  useEffect(() => {
    return editor.registerCommand(
      TOGGLE_CONNECT_COMMAND,
      (payload) => {
        if (payload) {
          connect();
        } else {
          disconnect();
        }
        return true;
      },
      COMMAND_PRIORITY_EDITOR,
    );
  }, [connect, disconnect, editor]);

  return cursorsContainer;
}

/** Tell the room whether the editor has the focus. */
export function useFocusTracking(editor: LexicalEditor, room: DocumentRoom) {
  useEffect(() => {
    return mergeRegister(
      editor.registerCommand(
        FOCUS_COMMAND,
        () => {
          room.presence.setLocal({focused: true});
          return false;
        },
        COMMAND_PRIORITY_EDITOR,
      ),
      editor.registerCommand(
        BLUR_COMMAND,
        () => {
          room.presence.setLocal({focused: false});
          return false;
        },
        COMMAND_PRIORITY_EDITOR,
      ),
    );
  }, [editor, room]);
}

export function useHistory(
  editor: LexicalEditor,
  binding: Binding,
): () => void {
  const undoManager = useMemo(
    () => createUndoManager(binding),
    [binding],
  );

  useEffect(() => {
    // A binding that stopped sends nothing, an undo included.
    const undo = () => {
      if (!binding.failure) {
        undoManager.undo();
      }
    };

    const redo = () => {
      if (!binding.failure) {
        undoManager.redo();
      }
    };

    return mergeRegister(
      editor.registerCommand(
        UNDO_COMMAND,
        () => {
          undo();
          return true;
        },
        COMMAND_PRIORITY_EDITOR,
      ),
      editor.registerCommand(
        REDO_COMMAND,
        () => {
          redo();
          return true;
        },
        COMMAND_PRIORITY_EDITOR,
      ),
    );
  });
  const clearHistory = useCallback(() => {
    undoManager.clear();
  }, [undoManager]);

  // Exposing undo and redo states
  React.useEffect(() => {
    const updateUndoRedoStates = () => {
      editor.dispatchCommand(
        CAN_UNDO_COMMAND,
        undoManager.canUndo(),
      );
      editor.dispatchCommand(
        CAN_REDO_COMMAND,
        undoManager.canRedo(),
      );
    };
    
    // Initial state update
    updateUndoRedoStates();
    
    // Loro UndoManager doesn't have event listeners like YJS
    // We would need to check state periodically or after operations
    // For now, update after each operation
    
    return () => {
      // No cleanup needed for Loro UndoManager events
    };
  }, [editor, undoManager]);

  return clearHistory;
}

/**
 * Remove what the editor held before the snapshot arrived.
 *
 * Every node the snapshot brought is mapped; a child of the root without a
 * mapping is the initial state Lexical committed on mount, which never went to
 * the room. The document wins. A room that is empty and will not be seeded by
 * this pane still gets one paragraph, as the Yjs binding gives it, so there is
 * somewhere to type. That paragraph stays this pane's own: it is not sent, so
 * two panes joining an empty room together do not each put a root in it. The
 * first keystroke into it sends it, root and all; and if another pane's root
 * arrives first, the integrator drops it for the document.
 */
function dropUnsyncedContent(
  editor: LexicalEditor,
  binding: Binding,
  initialEditorState?: InitialEditorStateType,
): void {
  editor.update(
    () => {
      const root = $getRoot();
      for (const child of root.getChildren()) {
        if (!binding.nodeMapper.hasLexicalMapping(child.getKey())) {
          child.remove();
        }
      }
      if (root.isEmpty() && !initialEditorState) {
        root.append($createParagraphNode());
      }
    },
    {discrete: true, tag: SKIP_COLLAB_TAG},
  );
}

function initializeEditor(
  editor: LexicalEditor,
  initialEditorState?: InitialEditorStateType,
): void {
  // Text used by the server-side default scaffold that fresh rooms are
  // pre-seeded with. When a room only contains this scaffold it should be
  // treated as empty so the host app's real initial content can replace it.
  const PLACEHOLDER_TEXTS = new Set([
    'Lexical with Loro',
    'Welcome to Lexical with Loro',
    'Type something...',
  ]);

  const hasMeaningfulContent = (): boolean => {
    const root = $getRoot();
    const children = root.getChildren();

    if (children.length === 0) {
      return false;
    }

    for (const child of children) {
      const type = child.getType();
      const text = child.getTextContent().trim();

      if (text.length > 0) {
        // Ignore the known default scaffold text so it can be overwritten by
        // the host app's initial content on a freshly created room.
        if (!PLACEHOLDER_TEXTS.has(text)) {
          return true;
        }
        continue;
      }

      // Ignore known scaffold placeholders used by some host apps before
      // collaboration bootstrap fills the real initial document.
      if (type !== 'paragraph' && type !== 'jupyter-output') {
        return true;
      }
    }

    return false;
  };

  // Only seed a room whose sole content is the (empty/scaffold) default.
  let shouldSeed = false;
  editor.getEditorState().read(() => {
    shouldSeed = !hasMeaningfulContent();
  });
  debugLog('[SEED-DEBUG] initializeEditor: shouldSeed=', shouldSeed, 'hasInitialState=', !!initialEditorState, 'type=', typeof initialEditorState);
  if (!shouldSeed || !initialEditorState) {
    return;
  }

  // Preferred path: a serialized editor state (string). Seed it INCREMENTALLY,
  // exactly as a human collaborator would build the document — append each
  // top-level block in its own commit, then remove the scaffold blocks one by
  // one. Each small, well-formed commit produces clean per-node "created"
  // mutations that the Loro binding propagates reliably. A single bulk
  // clear()+append emitted one large, malformed batch that failed to integrate
  // on remote peers (inline nodes arriving without a resolved parent), which is
  // why the second editor never received the initial content.
  if (typeof initialEditorState === 'string') {
    let serializedChildren: unknown[] = [];
    try {
      const serialized = JSON.parse(initialEditorState);
      serializedChildren = serialized?.root?.children ?? [];
    } catch (error) {
      // Not a rebuildable serialized state → fall back to a whole-state swap.
      editor.update(
        () => {
          editor.setEditorState(editor.parseEditorState(initialEditorState), {
            tag: HISTORY_MERGE_TAG,
          });
        },
        {tag: HISTORY_MERGE_TAG},
      );
      return;
    }

    // IMPORTANT: every seed update below is committed with `discrete: true`.
    // The remote snapshot import runs `editor.update({tag: SKIP_COLLAB_TAG})`
    // and that update is still queued when this bootstrap runs. Without
    // `discrete`, Lexical coalesces the queued remote update together with our
    // seed updates into a single reconciliation and unions their tags, so the
    // seed batch inherits `skip-collab` and the collab sync ignores it. A
    // leading discrete no-op flushes the pending remote (skip-collab) update on
    // its own, and each discrete seed update then commits as its own
    // reconciliation carrying only `history-merge`, so it propagates to peers.
    // eslint-disable-next-line @typescript-eslint/no-empty-function
    editor.update(() => {}, {tag: HISTORY_MERGE_TAG, discrete: true});

    // Clear any pending selection first: it may point at scaffold nodes we are
    // about to remove, which would otherwise crash selection-reading plugins
    // (e.g. the typeahead menu).
    editor.update(
      () => {
        $setSelection(null);
      },
      {tag: HISTORY_MERGE_TAG, discrete: true},
    );

    // Capture the scaffold blocks AFTER the leading discrete flush, so any
    // late-arriving remote scaffold nodes are included. We remove them BEFORE
    // appending the real content: the scaffold's position in the Loro tree does
    // not necessarily line up with its Lexical index, so appending after it
    // makes the computed Loro insertion index drift out of range. Removing the
    // scaffold first leaves both trees at an aligned empty root, after which
    // each appended block sits at a matching index in Lexical and Loro.
    let scaffoldKeys: string[] = [];
    editor.getEditorState().read(() => {
      scaffoldKeys = $getRoot()
        .getChildren()
        .map(child => child.getKey());
    });

    debugLog('[SEED-DEBUG] initializeEditor: seeding', serializedChildren.length, 'blocks, removing', scaffoldKeys.length, 'scaffold blocks first');

    // Remove the scaffold blocks one by one so both trees reach an aligned
    // empty root before we append the real content.
    for (const key of scaffoldKeys) {
      editor.update(
        () => {
          const node = $getNodeByKey(key);
          if (node) {
            node.remove();
          }
        },
        {tag: HISTORY_MERGE_TAG, discrete: true},
      );
    }

    // Append the real content block by block into the now-empty, aligned root
    // (each commit ≈ one collaborator action).
    let __blockIndex = 0;
    for (const serializedNode of serializedChildren) {
      const __idx = __blockIndex++;
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const __type = (serializedNode as any)?.type;
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const __childTypes = Array.isArray((serializedNode as any)?.children)
        ? // eslint-disable-next-line @typescript-eslint/no-explicit-any
          (serializedNode as any).children.map((c: any) => c?.type)
        : [];
      editor.update(
        () => {
          const root = $getRoot();
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          root.append($parseSerializedNode(serializedNode as any));
        },
        {tag: HISTORY_MERGE_TAG, discrete: true},
      );
      debugLog('[SEED-DEBUG] appended block', __idx, 'type=', __type, 'children=', __childTypes);
    }
    return;
  }

  // Non-string fallbacks (EditorState object or builder function).
  editor.update(
    () => {
      if (!hasMeaningfulContent()) {
        if (typeof initialEditorState === 'object') {
          editor.setEditorState(initialEditorState, {
            tag: HISTORY_MERGE_TAG,
          });
        } else if (typeof initialEditorState === 'function') {
          initialEditorState(editor);
        }
      }
    },
    {tag: HISTORY_MERGE_TAG},
  );
}
