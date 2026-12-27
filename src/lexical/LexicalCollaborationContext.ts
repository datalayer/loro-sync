/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import {createContext, useContext} from 'react';
import type {DocumentRoom} from './State';

/**
 * What the plugins of an editor read about its collaboration: whether it is
 * on, who the local collaborator is, and the room.
 */
export type CollaborationContextType = {
  isCollabActive: boolean;
  /** The local collaborator's name and color, as the room's presence has them. */
  name: string;
  color: string;
  /** The local peer id, as a decimal string. Empty before a room is bound. */
  clientID: string;
  room: DocumentRoom | null;
};

export const CollaborationContext = createContext<CollaborationContextType>({
  isCollabActive: false,
  name: '',
  color: '',
  clientID: '',
  room: null,
});

export function useCollaborationContext(): CollaborationContextType {
  return useContext(CollaborationContext);
}
