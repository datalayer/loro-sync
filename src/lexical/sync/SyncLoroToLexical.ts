/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { LoroEventBatch } from 'loro-crdt';
import { $addUpdateTag, $createParagraphNode, $getRoot, $getSelection, $isRangeSelection, $setSelection, COLLABORATION_TAG, HISTORIC_TAG, SKIP_COLLAB_TAG, SKIP_SCROLL_INTO_VIEW_TAG } from 'lexical';
import { Binding } from '../Bindings';
import type { DocumentRoom } from '../State';
import { $syncLocalCursorPosition, syncCursorPositions, SyncCursorPositionsFn, syncLexicalSelectionToLoro } from './SyncCursors';

// Import the new diff integrators
import { TreeIntegrator } from '../integrators/TreeIntegrator';
import { MapIntegrator } from '../integrators/MapIntegrator';
import { ListIntegrator } from '../integrators/ListIntegrator';
import { TextIntegrator } from '../integrators/TextIntegrator';
import { CounterIntegrator } from '../integrators/CounterIntegrator';
import { $moveSelectionToPreviousNode, doesSelectionNeedRecovering } from '../utils/Utils';
import { UnreadableDocumentError } from '../UnreadableDocumentError';

// Create singleton instances of the diff integrators (created once, reused across calls)
const treeIntegrator = new TreeIntegrator();
const mapIntegrator = new MapIntegrator();
const listIntegrator = new ListIntegrator();
const textIntegrator = new TextIntegrator();
const counterIntegrator = new CounterIntegrator();

export function syncLoroToLexical(
  binding: Binding,
  room: DocumentRoom,
  eventBatch: LoroEventBatch,
  isFromUndoManger: boolean,
  syncCursorPositionsFn: SyncCursorPositionsFn = syncCursorPositions,
): void {

  // A binding that stopped reads nothing more: the editor does not hold the
  // document, so no later change of it can be placed.
  if (binding.failure) {
    return;
  }

  const editor = binding.editor;
  const currentEditorState = editor._editorState;
  let failure: UnreadableDocumentError | null = null;

  // Batch all events into a single discrete editor.update() to avoid race conditions
  // Using discrete: true ensures immediate synchronous commit before other operations
  binding.editor.update(() => {
    
    // Clear selection temporarily to avoid cursor position conflicts during text updates
    const currentSelection = $getSelection();
    if (currentSelection) {
      $setSelection(null);
    }
    
    // Process Loro events and apply them to Lexical using the appropriate integrators
    for (const [index, event] of eventBatch.events.entries()) {
      try {
        switch (event.diff.type) {
          case 'tree':
            // Call internal method that doesn't wrap in editor.update()
            treeIntegrator.integrateInternal(event.diff as any, binding, room);
            break;

          case 'map':
            // Call internal method that doesn't wrap in editor.update()
            if (event.target) {
              mapIntegrator.integrateWithContextInternal(event.diff as any, event.target, binding, room);
            } else {
              mapIntegrator.integrateInternal(event.diff as any, binding, room);
            }
            break;

          case 'list':
            listIntegrator.integrateInternal(event.diff as any, binding, room);
            break;

          case 'text':
            textIntegrator.integrateInternal(event.diff as any, binding, room);
            break;

          case 'counter':
            counterIntegrator.integrateInternal(event.diff as any, binding, room);
            break;

          default:
            throw new Error(`Unsupported event diff type: ${(event.diff as any).type}. Supported types are: 'tree', 'map', 'list', 'text', 'counter'.`);
        }
      } catch (err) {
        // The room holds a node type this editor has not registered, found
        // before the integrator changed anything. Nothing more of the batch
        // is read: the update ends here and the binding stops.
        if (err instanceof UnreadableDocumentError) {
          failure = err;
          break;
        }
        // Logged, not rethrown. A throw here leaves `editor.update` — Lexical
        // then drops the whole pending state, every op of this batch with it,
        // while the Loro document has already taken the update: from that
        // moment the two sides disagree and each later batch fails on nodes
        // the editor never got. Skipping the one op keeps the rest.
        console.error(
          '[loro-collab] syncLoroToLexical: integrator threw for event',
          index,
          'diffType=',
          (event.diff as any)?.type,
          'target=',
          String((event as any)?.target),
          'diff=',
          JSON.stringify((event.diff as any)),
          err,
        );
      }
    }

    // Told from inside the update, which Lexical may run later than this
    // call when it is nested in another.
    if (failure) {
      binding.failure = failure;
      binding.onFailure?.(failure);
      return;
    }

    const selection = $getSelection();

    if ($isRangeSelection(selection)) {
      if (doesSelectionNeedRecovering(selection)) {
        const prevSelection = currentEditorState._selection;

        if ($isRangeSelection(prevSelection)) {
          $syncLocalCursorPosition(binding, room);
          if (doesSelectionNeedRecovering(selection)) {
            // If the selected node is deleted, move the selection to the previous or parent node.
            const anchorNodeKey = selection.anchor.key;
            $moveSelectionToPreviousNode(anchorNodeKey, currentEditorState);
          }
        }

        syncLexicalSelectionToLoro(
          binding,
          room,
          prevSelection,
          $getSelection(),
        );
      } else {
        $syncLocalCursorPosition(binding, room);
      }
    }

    if (!isFromUndoManger) {
      // If it is an external change, we don't want the current scroll position to get changed
      // since the user might've intentionally scrolled somewhere else in the document.
      $addUpdateTag(SKIP_SCROLL_INTO_VIEW_TAG);
    }
  },
  {
    onUpdate: () => {
      if (binding.failure) {
        return;
      }
      syncCursorPositionsFn(binding, room);
      // If there was a collision on the top level paragraph
      // we need to re-add a paragraph. To ensure this insertion properly syncs with other clients,
      // it must be placed outside of the update block above that has tags 'collaboration' or 'historic'.
      // And off this stack: `onUpdate` runs inside the commit, and an update
      // started from there is one Lexical 0.49 folds into recursive commits.
      queueMicrotask(() => {
        editor.update(() => {
          if ($getRoot().getChildrenSize() === 0) {
            $getRoot().append($createParagraphNode());
          }
        });
      });
    },
//    discrete: true,
    skipTransforms: true,
//    tag: isFromUndoManger ? HISTORIC_TAG : COLLABORATION_TAG,
    tag: SKIP_COLLAB_TAG
  });
}
