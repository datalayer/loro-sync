/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import type {LexicalCommand} from 'lexical';
import {createCommand} from 'lexical';
import type {Room} from '../core/room';
import {UndoManager} from 'loro-crdt';
import type {Binding} from './Bindings';

/** The room a Lexical editor binds to: a document. */
export type DocumentRoom = Room<'document'>;

export const CONNECTED_COMMAND: LexicalCommand<boolean> =
  createCommand('CONNECTED_COMMAND');

export const TOGGLE_CONNECT_COMMAND: LexicalCommand<boolean> =
  createCommand('TOGGLE_CONNECT_COMMAND');

export type Operation = {
  attributes: {
    __type: string;
  };
  insert: string | Record<string, unknown>;
};

export type Delta = Array<Operation>;

export type LoroNode = Record<string, unknown>;

export type LoroEvent = Record<string, unknown>;

export function createUndoManager(
  binding: Binding,
): UndoManager {
  
  // Create Loro UndoManager with configuration
  const undoManager = new UndoManager(binding.doc, {
    mergeInterval: 1000, // Merge operations within 1 second
    maxUndoSteps: 100,   // Keep up to 100 undo steps
    excludeOriginPrefixes: ['collab-', 'sync-'], // Exclude collaboration operations
    /*
    onPush: (isUndo, counterRange, event) => {
      // Save cursor positions when adding to undo stack
      const selection = binding.editor.getEditorState().read(() => {
        return binding.editor.getEditorState()._selection;
      });
      // Get cursors for the current state
      const cursors: Cursor[] = [];
      if (selection) {
        // TODO: Convert Lexical selection to Loro cursors
        // This would need to be implemented based on the specific selection format
      }
      return {
        value: binding.doc.toJSON(), // Save document state
        cursors: cursors
      };
    },
    onPop: (isUndo, metadata, counterRange) => {
      // Restore cursor positions when undoing/redoing
      if (metadata?.cursors && metadata.cursors.length > 0) {
        binding.editor.update(() => {
          // TODO: Restore selection state from cursors
          // This would need to convert Loro cursors back to Lexical selection
        });
      }
    }
    */
  });
  return undoManager;
}
