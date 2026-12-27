/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import type { BaseSelection, NodeKey, Point } from 'lexical';
import {
  $getNodeByKey,
  $getSelection,
  $isElementNode,
  $isLineBreakNode,
  $isRangeSelection,
  $isTextNode,
} from 'lexical';
import {createDOMRange, createRectsFromDOMRange} from '@lexical/selection';
import type { LoroTreeNode, TreeID } from 'loro-crdt';
import type { Binding } from '../Bindings';
import type { DocumentRoom } from '../State';
import type { DocumentSelection, PresenceState } from '../../core/presence';
import { isLiveTreeNode } from '../utils/Utils';

/**
 * One end of a selection, as presence carries it: the tree node it is in
 * and the offset inside it. Tree ids are the same for every peer; Lexical
 * node keys are not, and never travel.
 */
export type DocumentPoint = {
  treeId: TreeID;
  offset: number;
  pointType: 'text' | 'element';
};

type LoroCursor = DocumentPoint;

/** A point as the base64 string a document selection holds. */
export function encodeDocumentPoint(point: DocumentPoint): string {
  return btoa(JSON.stringify([point.treeId, point.offset, point.pointType === 'text' ? 0 : 1]));
}

/** The point of a base64 string, or null when it is not one. */
export function decodeDocumentPoint(encoded: string | null | undefined): DocumentPoint | null {
  if (!encoded) {
    return null;
  }
  try {
    const [treeId, offset, type] = JSON.parse(atob(encoded));
    if (typeof treeId !== 'string' || typeof offset !== 'number') {
      return null;
    }
    return { treeId: treeId as TreeID, offset, pointType: type === 0 ? 'text' : 'element' };
  } catch {
    return null;
  }
}

/*****************************************************************************/

export type CursorSelection = {
  anchor: {
    key: NodeKey;
    offset: number;
  };
  caret: HTMLElement;
  color: string;
  focus: {
    key: NodeKey;
    offset: number;
  };
  name: HTMLSpanElement;
  selections: Array<HTMLElement>;
};

export type CollabCursor = {
  color: string;
  name: string;
  selection: null | CursorSelection;
};

export type SyncCursorPositionsOptions = {
  /** The presence states to paint, by peer id. Default: the room's. */
  getPresenceStates?: (
    binding: Binding,
    room: DocumentRoom,
  ) => Map<string, PresenceState<DocumentSelection>>;
};

export type SyncCursorPositionsFn = (
  binding: Binding,
  room: DocumentRoom,
  options?: SyncCursorPositionsOptions,
) => void;

/*****************************************************************************/

// Helper function to find Loro tree node for a Lexical NodeKey (read-only lookup)
function findLoroTreeNodeForLexicalKey(nodeKey: NodeKey, binding: Binding): LoroTreeNode | null {
  try {
    const nodeMapper = binding.nodeMapper;
    const treeId = nodeMapper.getTreeIDByLexicalKey(nodeKey);
    if (!treeId) {
      return null;
    }
    const tree = binding.tree;
    if (isLiveTreeNode(tree, treeId)) {
      return tree.getNodeByID(treeId) || null;
    }
    return null;
  } catch (error) {
    console.warn('Failed to find Loro tree node for Lexical key:', nodeKey, error);
    return null;
  }
}

// Helper function to convert a Lexical Point to a Loro Cursor.
// The cursor data uses TreeIDs (stable across all clients) instead of NodeKeys
// (local to each editor instance) to ensure correct cross-client resolution.
function convertLexicalPointToCursor(point: Point, binding: Binding): LoroCursor | null {
  try {
    const node = $getNodeByKey(point.key);
    if (!node) {
      return null;
    }

    const nodeMapper = binding.nodeMapper;

    // --- Text node ---
    if ($isTextNode(node)) {
      const treeId = nodeMapper.getTreeIDByLexicalKey(point.key);
      if (!treeId) {
        return null;
      }
      const textContent = node.getTextContent();
      const offset = Math.min(point.offset, textContent.length);

      return {
        treeId,
        offset,
        pointType: 'text',
      };
    }

    // --- Element node (paragraphs, headings, table cells, …) ---
    if ($isElementNode(node)) {
      const children = node.getChildren();

      if (children.length === 0) {
        // Empty element (e.g. freshly-created paragraph after Enter)
        const treeId = nodeMapper.getTreeIDByLexicalKey(point.key);
        if (!treeId) return null;
        return { treeId, offset: point.offset, pointType: 'element' };
      }

      // Try to resolve the child at `point.offset`
      if (point.offset < children.length) {
        const child = children[point.offset];
        if (child) {
          const childTreeId = nodeMapper.getTreeIDByLexicalKey(child.getKey());
          if (childTreeId) {
            return {
              treeId: childTreeId,
              offset: 0,
              pointType: $isTextNode(child) ? 'text' : 'element',
            };
          }
        }
      }

      // Fallback: cursor is at/past the end of this element's children
      const treeId = nodeMapper.getTreeIDByLexicalKey(point.key);
      if (!treeId) return null;
      return { treeId, offset: point.offset, pointType: 'element' };
    }

    // --- Any other node type (decorator, linebreak, …) ---
    const treeId = nodeMapper.getTreeIDByLexicalKey(point.key);
    if (!treeId) return null;
    return { treeId, offset: point.offset, pointType: 'element' };
  } catch (error) {
    console.warn('Failed to convert Lexical point to Loro cursor:', error);
    return null;
  }
}

// Helper function to convert Loro cursor data back to Lexical selection.
// Always resolves via TreeID → NodeMapper → local NodeKey.
// NodeKeys are never transmitted between clients because they are
// editor-instance-local and would map to wrong nodes on the remote side.
function convertLoroSelectionToLexical(
  anchorCursor: LoroCursor | null,
  focusCursor: LoroCursor | null,
  binding: Binding
): { anchorKey: NodeKey; anchorOffset: number; focusKey: NodeKey; focusOffset: number } | null {
  try {
    if (!anchorCursor || !focusCursor) {
      return null;
    }

    const anchor = anchorCursor;
    const focus = focusCursor;
    const nodeMapper = binding.nodeMapper;

    let anchorKey: NodeKey | null = null;
    let focusKey: NodeKey | null = null;

    if (anchor.treeId) {
      anchorKey = nodeMapper.getLexicalKeyByLoroId(anchor.treeId);
    }
    if (focus.treeId) {
      focusKey = nodeMapper.getLexicalKeyByLoroId(focus.treeId);
    }

    if (!anchorKey || !focusKey) {
      // Mapping not yet available — tree operations may not have arrived yet.
      // Cursors will be re-synced after the next tree integration.
      return null;
    }

    return {
      anchorKey,
      anchorOffset: anchor.offset || 0,
      focusKey,
      focusOffset: focus.offset || 0,
    };
  } catch (error) {
    console.warn('Failed to convert Loro cursors to Lexical selection:', error);
    return null;
  }
}

// Helper function to set a point in Lexical selection
function $setPoint(point: Point, key: NodeKey, offset: number): void {
  if (point.key !== key || point.offset !== offset) {
    let anchorNode = $getNodeByKey(key);
    if (
      anchorNode !== null &&
      !$isElementNode(anchorNode) &&
      !$isTextNode(anchorNode)
    ) {
      const parent = anchorNode.getParentOrThrow();
      key = parent.getKey();
      offset = anchorNode.getIndexWithinParent();
      anchorNode = parent;
    }
    point.set(key, offset, $isElementNode(anchorNode) ? 'element' : 'text');
  }
}

// Helper functions for cursor UI management
function createCollabCursor(name: string, color: string): CollabCursor {
  return {
    color: color,
    name: name,
    selection: null,
  };
}

function createCursorSelection(
  cursor: CollabCursor,
  anchorKey: NodeKey,
  anchorOffset: number,
  focusKey: NodeKey,
  focusOffset: number,
  isCurrentUser: boolean = false,
): CursorSelection {
  const color = cursor.color;
  const caretColor = color;
  const nameBackgroundColor = color;

  const caret = document.createElement('span');
  caret.style.cssText = `position:absolute;top:0;bottom:0;right:-1px;width:2px;background-color:${caretColor};z-index:10;${isCurrentUser ? 'opacity:0.8;' : ''}`;
  const name = document.createElement('span');
  name.textContent = cursor.name;
  name.style.cssText = `position:absolute;left:-2px;top:-16px;background-color:${nameBackgroundColor};color:var(--fgColor-onEmphasis,#fff);line-height:12px;font-size:12px;padding:2px;font-family:Arial;font-weight:bold;white-space:nowrap;${isCurrentUser ? 'opacity:0.9;' : ''}`;
  caret.appendChild(name);
  
  return {
    anchor: { key: anchorKey, offset: anchorOffset },
    focus: { key: focusKey, offset: focusOffset },
    caret,
    color: cursor.color,
    name,
    selections: [],
  };
}

function destroyCursor(binding: Binding, cursor: CollabCursor): void {
  const selection = cursor.selection;
  if (selection !== null) {
    destroySelection(binding, selection);
    cursor.selection = null;
  }
}

function destroySelection(binding: Binding, selection: CursorSelection): void {
  const cursorsContainer = binding.cursorsContainer;

  if (cursorsContainer !== null) {
    const selections = selection.selections;
    const selectionsLength = selections.length;

    for (let i = 0; i < selectionsLength; i++) {
      cursorsContainer.removeChild(selections[i]);
    }
  }
}

/*****************************************************************************/

export function syncCursorPositions(
  binding: Binding,
  room: DocumentRoom,
  options?: SyncCursorPositionsOptions,
): void {
  // Nowhere to paint yet: the next presence change paints.
  if (binding.cursorsContainer === null) {
    return;
  }
  const { getPresenceStates = getPresenceStatesDefault } = options ?? {};
  const states = getPresenceStates(binding, room);
  const localClientID = binding.clientID;
  const cursors = binding.cursors;
  const editor = binding.editor;
  const nodeMap = editor._editorState._nodeMap;
  const visitedClientIDs = new Set<string>();

  for (const [clientID, state] of states) {
    // The local caret is the browser's own: only the others are painted.
    if (clientID === localClientID) {
      continue;
    }
    visitedClientIDs.add(clientID);
    const color = state.user.color;
    const displayName = state.user.name;
    let selection = null;

    let cursor = cursors.get(clientID);

    if (cursor === undefined) {
      cursor = createCollabCursor(displayName, color);
      cursors.set(clientID, cursor);
    } else if (cursor.name !== displayName) {
      cursor.name = displayName;
      if (cursor.selection) {
        cursor.selection.name.textContent = displayName;
      }
    }

    // Painted whenever there is a selection, whatever `focused` says: the
    // selection can be published before the focus is.
    const anchorPos = decodeDocumentPoint(state.selection?.anchor);
    const focusPos = decodeDocumentPoint(state.selection?.focus);

    if (anchorPos !== null && focusPos !== null) {
      const selectionInfo = convertLoroSelectionToLexical(anchorPos, focusPos, binding);

      if (selectionInfo) {
        const { anchorKey, anchorOffset, focusKey, focusOffset } = selectionInfo;
        selection = cursor.selection;

        if (selection === null) {
          selection = createCursorSelection(
            cursor,
            anchorKey,
            anchorOffset,
            focusKey,
            focusOffset,
            false,
          );
        } else {
          const anchor = selection.anchor;
          const focus = selection.focus;
          anchor.key = anchorKey;
          anchor.offset = anchorOffset;
          focus.key = focusKey;
          focus.offset = focusOffset;
        }
      }
    }

    updateCursor(binding, cursor, selection, nodeMap, false);
  }

  // Those who left.
  for (const clientID of Array.from(cursors.keys())) {
    if (!visitedClientIDs.has(clientID)) {
      const cursor = cursors.get(clientID);
      if (cursor !== undefined) {
        destroyCursor(binding, cursor);
        cursors.delete(clientID);
      }
    }
  }
}

function getPresenceStatesDefault(
  _binding: Binding,
  room: DocumentRoom,
): Map<string, PresenceState<DocumentSelection>> {
  return room.presence.states();
}

// Function to update cursor visualization in the DOM
function updateCursor(
  binding: Binding,
  cursor: CollabCursor,
  nextSelection: CursorSelection | null,
  nodeMap: any, // LexicalEditor NodeMap type
  isCurrentUser: boolean = false,
): void {
  const editor = binding.editor;
  const rootElement = editor.getRootElement();
  const cursorsContainer = binding.cursorsContainer;

  if (cursorsContainer === null || rootElement === null) {
    return;
  }

  // The cursorsContainer is a position:fixed overlay covering the viewport.
  // Use its own getBoundingClientRect() as the coordinate reference,
  // so that absolute children are positioned correctly relative to it.
  const containerRect = cursorsContainer.getBoundingClientRect();
  const prevSelection = cursor.selection;

  if (nextSelection === null) {
    if (prevSelection === null) {
      return;
    } else {
      cursor.selection = null;
      destroySelection(binding, prevSelection);
      return;
    }
  } else {
    cursor.selection = nextSelection;
  }

  const caret = nextSelection.caret;
  const color = nextSelection.color;
  const selections = nextSelection.selections;
  const anchor = nextSelection.anchor;
  const focus = nextSelection.focus;
  const anchorKey = anchor.key;
  const focusKey = focus.key;
  const anchorNode = nodeMap.get(anchorKey);
  const focusNode = nodeMap.get(focusKey);

  if (anchorNode == null || focusNode == null) {
    return;
  }

  // Determine if the selection is collapsed (cursor only) or expanded (text selected)
  const isCollapsed = anchorKey === focusKey && anchor.offset === focus.offset;

  let selectionRects: Array<DOMRect>;

  // Handle collapsed selection on a linebreak
  if (anchorNode === focusNode && $isLineBreakNode(anchorNode)) {
    const brElement = editor.getElementByKey(anchorKey) as HTMLElement;
    if (brElement) {
      const brRect = brElement.getBoundingClientRect();
      selectionRects = [brRect];
    } else {
      selectionRects = [];
    }
  } else {
    const range = createDOMRange(
      editor,
      anchorNode,
      anchor.offset,
      focusNode,
      focus.offset,
    );

    if (range === null) {
      return;
    }

    if (isCollapsed) {
      // For collapsed cursors, get all rects (including zero-width) to position the caret.
      // createRectsFromDOMRange filters out rects with width < 1, so use the raw
      // range rect as a fallback for caret positioning.
      selectionRects = createRectsFromDOMRange(editor, range);
      if (selectionRects.length === 0) {
        // Fallback: use the bounding rect of the collapsed range
        const boundingRect = range.getBoundingClientRect();
        if (boundingRect.height > 0) {
          selectionRects = [boundingRect];
        }
      }
    } else {
      selectionRects = createRectsFromDOMRange(editor, range);
    }
  }

  const selectionsLength = selections.length;
  const selectionRectsLength = selectionRects.length;

  for (let i = 0; i < selectionRectsLength; i++) {
    const selectionRect = selectionRects[i];
    let selection = selections[i];

    if (selection === undefined) {
      selection = document.createElement('span');
      selections[i] = selection;
      const selectionBg = document.createElement('span');
      selection.appendChild(selectionBg);
      cursorsContainer.appendChild(selection);
    }

    const top = selectionRect.top - containerRect.top;
    const left = selectionRect.left - containerRect.left;
    // For collapsed cursors, give the wrapper a minimum width so the caret
    // (positioned inside) is not clipped by some browsers.
    const effectiveWidth = isCollapsed ? Math.max(selectionRect.width, 4) : selectionRect.width;
    const style = `position:absolute;top:${top}px;left:${left}px;height:${selectionRect.height}px;width:${effectiveWidth}px;pointer-events:none;z-index:10;overflow:visible;`;
    selection.style.cssText = style;

    if (isCollapsed) {
      // Collapsed cursor: hide the background span.
      (selection.firstChild as HTMLSpanElement).style.cssText =
        `position:absolute;left:0;top:0;width:0;height:0;`;
      // Make the caret clearly visible with explicit height and a bright border-left for contrast.
      caret.style.cssText = `position:absolute;top:0;left:0;width:2px;height:${selectionRect.height}px;background-color:${color};z-index:10;`;
    } else if (isCurrentUser) {
      // Current user's expanded selection: very subtle since the browser already
      // shows the native selection highlight.
      (selection.firstChild as HTMLSpanElement).style.cssText =
        `position:absolute;left:0;top:0;width:${selectionRect.width}px;height:${selectionRect.height}px;` +
        `background-color:${color};opacity:0.08;border-radius:2px;pointer-events:none;`;
    } else {
      // Remote user's expanded selection: clearly visible with transparency.
      // The user's color is shown as a translucent overlay so the text beneath
      // remains readable.
      (selection.firstChild as HTMLSpanElement).style.cssText =
        `position:absolute;left:0;top:0;width:${selectionRect.width}px;height:${selectionRect.height}px;` +
        `background-color:${color};opacity:0.25;border-radius:2px;pointer-events:none;`;
    }

    if (i === selectionRectsLength - 1) {
      if (caret.parentNode !== selection) {
        selection.appendChild(caret);
      }
    }
  }

  for (let i = selectionsLength - 1; i >= selectionRectsLength; i--) {
    const selection = selections[i];
    cursorsContainer.removeChild(selection);
    selections.pop();
  }
}

export function syncLexicalSelectionToLoro(
  binding: Binding,
  room: DocumentRoom,
  prevSelection: null | BaseSelection,
  nextSelection: null | BaseSelection,
): void {
  const presence = room.presence;
  const current = presence.local()?.selection ?? null;

  let anchorPos: LoroCursor | null = null;
  let focusPos: LoroCursor | null = null;

  if ($isRangeSelection(nextSelection)) {
    anchorPos = convertLexicalPointToCursor(nextSelection.anchor, binding);
    focusPos = convertLexicalPointToCursor(nextSelection.focus, binding);
  } else if (nextSelection !== null) {
    // Not a range selection (a node selection): nothing to say.
    return;
  }

  const next: DocumentSelection | null =
    anchorPos !== null && focusPos !== null
      ? { anchor: encodeDocumentPoint(anchorPos), focus: encodeDocumentPoint(focusPos) }
      : null;

  if (
    (current === null && next === null) ||
    (current !== null &&
      next !== null &&
      current.anchor === next.anchor &&
      current.focus === next.focus)
  ) {
    return;
  }

  // A selection means the editor has the focus, even when the focus event
  // has not come yet. The presence throttles what is published.
  presence.setLocal(next !== null ? { selection: next, focused: true } : { selection: null });
}

/*****************************************************************************/

export function $syncLocalCursorPosition(
  binding: Binding,
  room: DocumentRoom,
): void {
  const local = room.presence.local()?.selection;
  if (!local) {
    return;
  }
  const anchorPos = decodeDocumentPoint(local.anchor);
  const focusPos = decodeDocumentPoint(local.focus);

  if (anchorPos !== null && focusPos !== null) {
    const selectionInfo = convertLoroSelectionToLexical(anchorPos, focusPos, binding);

    if (selectionInfo) {
      const { anchorKey, anchorOffset, focusKey, focusOffset } = selectionInfo;
      const selection = $getSelection();

      if (!$isRangeSelection(selection)) {
        return;
      }

      $setPoint(selection.anchor, anchorKey, anchorOffset);
      $setPoint(selection.focus, focusKey, focusOffset);
    }
  }
}
