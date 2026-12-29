/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import type {LexicalEditor} from 'lexical';
import {Klass, LexicalNode} from 'lexical';
import type {LoroDoc, LoroTree} from 'loro-crdt';
import { invariant } from './utils/Invariant';
import type {CollabCursor} from './sync/SyncCursors';
import { getLoroTree } from './utils/Utils';
import { NodeMapper, initializeNodeMapper } from './nodes/NodesMapper';
import type {DocumentRoom} from './State';
import type {UnreadableDocumentError} from './UnreadableDocumentError';
import { isDebugEnabled, setupLoroDebugging, debugLog } from './Debug';

/** A peer of the room: its Loro peer id as a decimal string, the key of its presence. */
export type ClientID = string;

export type Binding = {
  tree: LoroTree;
  clientID: ClientID;
  cursors: Map<ClientID, CollabCursor>;
  cursorsContainer: null | HTMLElement;
  doc: LoroDoc;
  editor: LexicalEditor;
  id: string;
  nodeProperties: Map<string, Array<string>>;
  excludedProperties: ExcludedProperties;
  nodeMapper: NodeMapper;
  /**
   * Why the binding stopped for good: the room holds what this editor cannot
   * read. Set once; from then nothing is read from the room or sent to it.
   */
  failure: UnreadableDocumentError | null;
  /** Told the failure when it is set: `bindEditor` stops the binding there. */
  onFailure?: (failure: UnreadableDocumentError) => void;
  // Async commit properties
  commitTimeout?: NodeJS.Timeout | null;
  pendingCommit?: boolean;
};

export type ExcludedProperties = Map<Klass<LexicalNode>, Set<string>>;

export function createBinding(
  editor: LexicalEditor,
  room: DocumentRoom,
  excludedProperties?: ExcludedProperties,
): Binding {
  const doc = room.doc;
  const id = room.id;

  invariant(
    doc !== undefined && doc !== null,
    'createBinding: the room has no document',
  );

  // The tree is filled by the room's sync, or already is when the room synced first.
  const tree = getLoroTree(doc);

  const clientID = room.peerId;

  const binding: Binding = {
    clientID: clientID,
    cursors: new Map(),
    cursorsContainer: null,
    doc,
    editor,
    tree,
    excludedProperties: excludedProperties || new Map(),
    id,
    nodeProperties: new Map(),
    nodeMapper: null as any, // Will be initialized below
    failure: null,
    // Initialize async commit properties
    commitTimeout: null,
    pendingCommit: false,
  };

  // Initialize the NodeMapper with the binding
  binding.nodeMapper = initializeNodeMapper(binding);

  // Setup debugging utilities only if debug is enabled via URL parameter
  if (isDebugEnabled()) {
    setupLoroDebugging(binding);
    debugLog(' Loro debugging enabled via ?debug=true URL parameter');
  }

  return binding;
}

/**
 * Schedules an asynchronous commit for the binding to reduce latency with large documents.
 * Uses debouncing to prevent excessive commits during rapid mutations.
 * 
 * @param binding - The binding to commit
 * @param delay - Debounce delay in milliseconds (default: 100ms)
 */
export function scheduleAsyncCommit(binding: Binding, delay: number = 500): void {
  // Clear any existing timeout
  if (binding.commitTimeout) {
    clearTimeout(binding.commitTimeout);
  }
  
  // Mark that we have pending changes
  binding.pendingCommit = true;
  
  // Schedule the commit after the specified delay
  binding.commitTimeout = setTimeout(() => {
    if (binding.pendingCommit) {
      try {
        // Perform the actual commit
        binding.doc.commit({ origin: binding.doc.peerIdStr });
        debugLog(' Async commit completed for binding:', binding.id);
      } catch (error) {
        console.error(' Async commit failed for binding:', binding.id, error);
      }
      
      // Reset pending state
      binding.pendingCommit = false;
    }
    binding.commitTimeout = null;
  }, delay);
}

/**
 * Forces an immediate commit if there are pending changes.
 * Useful for ensuring changes are committed before important operations.
 * 
 * @param binding - The binding to commit
 */
export function flushPendingCommit(binding: Binding): void {
  if (binding.commitTimeout) {
    clearTimeout(binding.commitTimeout);
    binding.commitTimeout = null;
  }
  
  if (binding.pendingCommit) {
    binding.doc.commit({ origin: binding.doc.peerIdStr });
    binding.pendingCommit = false;
    debugLog(' Forced commit completed for binding:', binding.id);
  }
}

// Export debug utilities for development use
export { setupLoroDebugging, addDebugPanel, logTreeStructure, verifyTreeStructure } from './Debug';
