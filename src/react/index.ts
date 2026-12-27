/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * React hooks over a room: join one for the life of a component, and read
 * its state and its presence. No component is shipped here.
 */

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  type Collaborator,
  type JoinRoomOptions,
  type Kind,
  type PeerPresence,
  type PresenceState,
  type Room,
  type RoomClose,
  type RoomError,
  type RoomStatus,
  type SelectionByKind,
  joinRoom,
} from '../core';

export type RoomState = {
  status: RoomStatus;
  synced: boolean;
  readOnly: boolean;
  /**
   * The last error the room told, cleared when it syncs again. While the
   * room is open elsewhere (close code 4009) it is `open_elsewhere`, not
   * fatal: the room keeps trying.
   */
  error: RoomError | null;
  /** How the last connection ended (`room.lastClose`), null while none did. */
  lastClose: RoomClose | null;
};

const NO_ROOM: RoomState = {
  status: 'disconnected',
  synced: false,
  readOnly: false,
  error: null,
  lastClose: null,
};
const NO_PEERS: Collaborator<never>[] = [];
const NO_OWN_PEERS: PeerPresence<never>[] = [];
const noop = () => {};

/**
 * The state of a room, re-rendering when it changes. For a room the host
 * owns; `useRoom` already returns it for the room it joins.
 */
export function useRoomState(room: Room | null | undefined): RoomState {
  const [state, setState] = useState<RoomState>(NO_ROOM);
  useEffect(() => {
    if (!room) {
      setState(NO_ROOM);
      return;
    }
    let error: RoomError | null = null;
    const read = () =>
      setState({
        status: room.status,
        synced: room.synced,
        readOnly: room.readOnly,
        error,
        lastClose: room.lastClose,
      });
    read();
    const offs = [
      room.on('status', read),
      room.on('synced', (synced) => {
        if (synced) {
          error = null;
        }
        read();
      }),
      room.on('readOnly', read),
      room.on('error', (roomError) => {
        error = roomError;
        read();
      }),
    ];
    return () => offs.forEach((off) => off());
  }, [room]);
  return state;
}

/**
 * Join a room for as long as the component is mounted and `url`, `kind` and
 * `id` stay the same; leave it after. Pass null to join nothing. A new
 * `token` function or `user` object does not rejoin the room: the latest
 * function is the one asked when a token is needed.
 */
export function useRoom<K extends Kind>(
  options: JoinRoomOptions<K> | null | undefined,
): RoomState & { room: Room<K> | null } {
  const latest = useRef(options);
  latest.current = options;
  const [room, setRoom] = useState<Room<K> | null>(null);
  const url = options?.url;
  const kind = options?.kind;
  const id = options?.id;
  useEffect(() => {
    const current = latest.current;
    if (!current || !url || !kind || !id) {
      setRoom(null);
      return;
    }
    const token = current.token;
    const joined = joinRoom<K>({
      ...current,
      token:
        typeof token === 'function'
          ? () => {
              const source = latest.current?.token;
              return typeof source === 'function' ? source() : (source ?? '');
            }
          : token,
    });
    setRoom(joined);
    return () => {
      joined.close();
    };
  }, [url, kind, id]);

  // The user may change while the room is open: a new name, a new color.
  const user = options?.user;
  const userKey = user ? `${user.id}\n${user.name}\n${user.color}\n${user.avatarUrl ?? ''}` : '';
  useEffect(() => {
    if (room && latest.current?.user) {
      room.presence.setUser(latest.current.user);
    }
  }, [room, userKey]);

  const state = useRoomState(room);
  return useMemo(() => ({ room, ...state }), [room, state]);
}

/**
 * The others in the room, one entry per user id: one avatar per person,
 * however many tabs they have open. The local user is never in it, nor
 * through another of its tabs (`useOwnPeers`). Re-renders when presence
 * changes.
 */
export function useCollaborators<K extends Kind>(
  room: Room<K> | null | undefined,
): Collaborator<SelectionByKind[K]>[] {
  const subscribe = useCallback(
    (onChange: () => void) => (room ? room.presence.subscribe(onChange) : noop),
    [room],
  );
  const snapshot = useCallback(
    () => (room ? room.presence.peers() : (NO_PEERS as Collaborator<SelectionByKind[K]>[])),
    [room],
  );
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/**
 * The local user's other connections (another tab, another device), one
 * entry per peer with its selection: what `useCollaborators` leaves out.
 * Re-renders when presence changes.
 */
export function useOwnPeers<K extends Kind>(
  room: Room<K> | null | undefined,
): PeerPresence<SelectionByKind[K]>[] {
  const subscribe = useCallback(
    (onChange: () => void) => (room ? room.presence.subscribe(onChange) : noop),
    [room],
  );
  const snapshot = useCallback(
    () => (room ? room.presence.ownPeers() : (NO_OWN_PEERS as PeerPresence<SelectionByKind[K]>[])),
    [room],
  );
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/** The others, and how to say where the local peer is. */
export function usePresence<K extends Kind>(
  room: Room<K> | null | undefined,
): {
  peers: Collaborator<SelectionByKind[K]>[];
  /** Throttled by the room: call it as often as the selection moves. */
  setLocal: (patch: { selection?: SelectionByKind[K] | null; focused?: boolean }) => void;
  /** The local state as last set. */
  getLocal: () => PresenceState<SelectionByKind[K]> | null;
} {
  const peers = useCollaborators(room);
  const setLocal = useCallback(
    (patch: { selection?: SelectionByKind[K] | null; focused?: boolean }) => {
      room?.presence.setLocal(patch);
    },
    [room],
  );
  const getLocal = useCallback(() => (room ? room.presence.local() : null), [room]);
  return useMemo(() => ({ peers, setLocal, getLocal }), [peers, setLocal, getLocal]);
}
