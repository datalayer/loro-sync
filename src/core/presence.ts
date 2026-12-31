/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * Who is in a room, and where: one EphemeralStore per room, one entry per
 * peer, keyed by the peer id as a decimal string. Nothing here is shared
 * between rooms.
 */

import { EphemeralStore } from 'loro-crdt';
import type { Kind } from './kinds';

/** Who a peer is. The same for every tab and device of one person. */
export type PresenceUser = {
  id: string;
  name: string;
  color: string;
  avatarUrl?: string;
};

/** A document selection: two points, each a base64 string. */
export type DocumentSelection = { anchor: string; focus: string };

/** A spreadsheet selection, in the shapes @datalayer/cells defines. */
export type SpreadsheetSelection = {
  sheet: string;
  zones: readonly unknown[];
  active: unknown;
  editing?: unknown;
};

/**
 * A deck selection: the slide, and the path to what is selected inside it,
 * relative to the slide: `{slide: 's1', path: ['items', 2, 'detail']}`.
 */
export type DeckSelection = { slide: string; path?: Array<string | number> };

/**
 * A notebook selection: the cell, and a caret or a range in its source as
 * base64 encoded Loro cursors on the cell's source text.
 */
export type NotebookSelection = { cell: string; anchor?: string; focus?: string };

/** The card a person has open on a board. */
export type BoardSelection = { card: string };

export type SelectionByKind = {
  document: DocumentSelection;
  spreadsheet: SpreadsheetSelection;
  deck: DeckSelection;
  notebook: NotebookSelection;
  board: BoardSelection;
};

/** The value a peer publishes. */
export type PresenceState<S = unknown> = {
  user: PresenceUser;
  kind: Kind;
  selection: S | null;
  focused: boolean;
  /** When this was published, ms since the epoch on the publisher's clock. */
  at: number;
};

/** One connection of a collaborator: a tab, a device. */
export type PeerPresence<S = unknown> = {
  peerId: string;
  selection: S | null;
  focused: boolean;
  at: number;
};

/**
 * A person in the room, whatever the kind. Several peers of one user (tabs,
 * devices) are one collaborator: one avatar per person; `selection` and `focused` are those of the peer that is
 * focused, or else published last, and `peers` keeps every peer's own.
 */
export type Collaborator<S = unknown> = {
  id: string;
  name: string;
  color: string;
  avatarUrl?: string;
  peerIds: string[];
  selection: S | null;
  focused: boolean;
  peers: PeerPresence<S>[];
};

export type PresenceEvent = {
  added: string[];
  updated: string[];
  removed: string[];
  /** True when the change is the local peer's own. */
  local: boolean;
};

export type PresenceOptions = {
  /** The local peer id, as a decimal string. */
  peerId: string;
  user: PresenceUser;
  kind: Kind;
  /** A peer that published nothing for this long is gone. Default 30 000 ms. */
  timeoutMs?: number;
  /** The least time between two publications of the local state. Default 50 ms. */
  throttleMs?: number;
  /** How often the local state is published again so it does not expire. Default 10 000 ms. */
  heartbeatMs?: number;
};

const DEFAULT_TIMEOUT_MS = 30_000;
const DEFAULT_THROTTLE_MS = 50;
const DEFAULT_HEARTBEAT_MS = 10_000;

function isState(value: unknown): value is PresenceState {
  if (!value || typeof value !== 'object') {
    return false;
  }
  const user = (value as PresenceState).user;
  return Boolean(user) && typeof user === 'object' && typeof user.id === 'string';
}

function unrefTimer(timer: unknown): void {
  const candidate = timer as { unref?: () => void };
  if (candidate && typeof candidate.unref === 'function') {
    candidate.unref();
  }
}

export class Presence<S = unknown> {
  readonly peerId: string;
  readonly kind: Kind;
  private user: PresenceUser;
  private readonly timeoutMs: number;
  private readonly throttleMs: number;
  private readonly heartbeatMs: number;
  private store: EphemeralStore;
  private unsubscribeStore: Array<() => void> = [];
  private selection: S | null = null;
  private focused = false;
  private hasLocal = false;
  private lastPublishedAt = 0;
  /** When the store was last written for the local peer, read after the write. */
  private lastWrittenAt = 0;
  private trailing: ReturnType<typeof setTimeout> | null = null;
  private keepAlive: ReturnType<typeof setInterval> | null = null;
  private listeners = new Set<(event: PresenceEvent) => void>();
  private localUpdateListeners = new Set<(bytes: Uint8Array) => void>();
  private peersCache: Collaborator<S>[] | null = null;
  private ownPeersCache: PeerPresence<S>[] | null = null;
  private destroyed = false;

  constructor(options: PresenceOptions) {
    this.peerId = options.peerId;
    this.kind = options.kind;
    this.user = options.user;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.throttleMs = options.throttleMs ?? DEFAULT_THROTTLE_MS;
    this.heartbeatMs = options.heartbeatMs ?? DEFAULT_HEARTBEAT_MS;
    this.store = this.createStore();
  }

  /**
   * Say where the local peer is. Cheap to call on every keystroke or pointer
   * move: the value is kept at once and published at most once per
   * `throttleMs`, and never twice in one millisecond (of two values written
   * in the same millisecond, the others would keep the first). A lone call
   * is published at once; of several in a row, the last value always goes out.
   */
  setLocal(patch: { selection?: S | null; focused?: boolean }): void {
    if (this.destroyed) {
      return;
    }
    let changed = !this.hasLocal;
    if ('selection' in patch && patch.selection !== this.selection) {
      this.selection = patch.selection ?? null;
      changed = true;
    }
    if (typeof patch.focused === 'boolean' && patch.focused !== this.focused) {
      this.focused = patch.focused;
      changed = true;
    }
    if (!changed) {
      return;
    }
    this.hasLocal = true;
    this.schedulePublish();
  }

  /** Who the local peer is. */
  getUser(): PresenceUser {
    return this.user;
  }

  /** Change who the local peer is (a renamed user, a new color). */
  setUser(user: PresenceUser): void {
    this.user = user;
    this.peersCache = null;
    this.ownPeersCache = null;
    if (this.hasLocal) {
      this.schedulePublish();
    }
  }

  /** The local peer's state as last set, published or not yet. */
  local(): PresenceState<S> | null {
    if (!this.hasLocal) {
      return null;
    }
    return {
      user: this.user,
      kind: this.kind,
      selection: this.selection,
      focused: this.focused,
      at: this.lastPublishedAt,
    };
  }

  /** Every published state by peer id, the local one included. */
  states(): Map<string, PresenceState<S>> {
    const states = new Map<string, PresenceState<S>>();
    if (this.destroyed) {
      // A closed room has nobody in it: the store refuses a read once destroyed.
      return states;
    }
    const all = this.store.getAllStates() as Record<string, unknown>;
    for (const peerId of Object.keys(all)) {
      const value = all[peerId];
      if (isState(value)) {
        states.set(peerId, value as PresenceState<S>);
      }
    }
    return states;
  }

  /**
   * The others in the room, one entry per user id: one avatar per person,
   * however many tabs or devices they have open (`Collaborator.peers` keeps
   * each one's selection). The local user is never in it, nor through another
   * of its tabs: those are `ownPeers()`. The array is the same object until
   * presence changes, so it can be used as a store snapshot.
   */
  peers(): Collaborator<S>[] {
    if (this.peersCache) {
      return this.peersCache;
    }
    const byUser = new Map<string, Collaborator<S>>();
    for (const [peerId, state] of this.states()) {
      // The local user is not one of the others, whichever tab or device it is on.
      if (peerId === this.peerId || state.user.id === this.user.id) {
        continue;
      }
      const peer: PeerPresence<S> = {
        peerId,
        selection: state.selection ?? null,
        focused: Boolean(state.focused),
        at: typeof state.at === 'number' ? state.at : 0,
      };
      let collaborator = byUser.get(state.user.id);
      if (!collaborator) {
        collaborator = {
          id: state.user.id,
          name: state.user.name,
          color: state.user.color,
          ...(state.user.avatarUrl ? { avatarUrl: state.user.avatarUrl } : {}),
          peerIds: [],
          selection: null,
          focused: false,
          peers: [],
        };
        byUser.set(state.user.id, collaborator);
      }
      collaborator.peerIds.push(peerId);
      collaborator.peers.push(peer);
    }
    const collaborators = Array.from(byUser.values());
    for (const collaborator of collaborators) {
      collaborator.peers.sort((a, b) => (a.peerId < b.peerId ? -1 : 1));
      collaborator.peerIds.sort();
      let lead = collaborator.peers[0];
      for (const peer of collaborator.peers) {
        if (
          (peer.focused && !lead.focused) ||
          (peer.focused === lead.focused && peer.at > lead.at)
        ) {
          lead = peer;
        }
      }
      collaborator.selection = lead.selection;
      collaborator.focused = lead.focused;
    }
    collaborators.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : a.id < b.id ? -1 : 1));
    this.peersCache = collaborators;
    return collaborators;
  }

  /**
   * The local user's other connections (another tab, another device), one
   * entry per peer with its own selection: what `peers()` leaves out, for an
   * editor that draws the caret of the same person's other tab. Sorted by
   * peer id; the same array until presence changes.
   */
  ownPeers(): PeerPresence<S>[] {
    if (this.ownPeersCache) {
      return this.ownPeersCache;
    }
    const own: PeerPresence<S>[] = [];
    for (const [peerId, state] of this.states()) {
      if (peerId !== this.peerId && state.user.id === this.user.id) {
        own.push({
          peerId,
          selection: state.selection ?? null,
          focused: Boolean(state.focused),
          at: typeof state.at === 'number' ? state.at : 0,
        });
      }
    }
    own.sort((a, b) => (a.peerId < b.peerId ? -1 : 1));
    this.ownPeersCache = own;
    return own;
  }

  /** Told each time someone arrives, moves or leaves. */
  subscribe(listener: (event: PresenceEvent) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /* What follows is for a transport: the room uses it, a host does not. */

  /** Take presence bytes received from the room. */
  apply(bytes: Uint8Array): void {
    if (!this.destroyed && bytes.length > 0) {
      this.store.apply(bytes);
    }
  }

  /** The local state as bytes, or null when nothing was published. */
  encodeLocal(): Uint8Array | null {
    if (this.destroyed || !this.hasLocal || this.store.get(this.peerId) === undefined) {
      return null;
    }
    return this.store.encode(this.peerId);
  }

  /** The bytes to send each time the local state is published or withdrawn. */
  onLocalUpdate(listener: (bytes: Uint8Array) => void): () => void {
    this.localUpdateListeners.add(listener);
    return () => {
      this.localUpdateListeners.delete(listener);
    };
  }

  /** Publish now, without waiting for the throttle. */
  flush(): void {
    this.clearTrailing();
    if (this.hasLocal && !this.destroyed) {
      this.write();
    }
  }

  /**
   * Forget everyone else: the connection is gone and what they published may
   * be stale. The local state stays and is published again.
   */
  reset(): void {
    if (this.destroyed) {
      return;
    }
    const removed = this.store.keys().filter((key) => key !== this.peerId);
    this.disposeStore();
    this.store = this.createStore();
    this.peersCache = null;
    this.ownPeersCache = null;
    if (this.hasLocal) {
      this.clearTrailing();
      this.write();
    }
    if (removed.length > 0) {
      this.emit({ added: [], updated: [], removed, local: false });
    }
  }

  /** Withdraw the local state, so the others see this peer leave at once. */
  leave(): void {
    this.clearTrailing();
    if (this.hasLocal && !this.destroyed) {
      this.hasLocal = false;
      this.write();
    }
  }

  destroy(): void {
    if (this.destroyed) {
      return;
    }
    this.destroyed = true;
    this.clearTrailing();
    this.disposeStore();
    this.listeners.clear();
    this.localUpdateListeners.clear();
  }

  private createStore(): EphemeralStore {
    const store = new EphemeralStore(this.timeoutMs);
    this.unsubscribeStore = [
      store.subscribe((event) => {
        this.peersCache = null;
        this.ownPeersCache = null;
        this.emit({
          added: event.added,
          updated: event.updated,
          removed: event.removed,
          local: event.by === 'local',
        });
      }),
      store.subscribeLocalUpdates((bytes) => {
        for (const listener of Array.from(this.localUpdateListeners)) {
          listener(bytes);
        }
      }),
    ];
    // An entry not refreshed within the timeout (30 s on the server) is
    // dropped by every store, the local one included: publish again well before.
    this.keepAlive = setInterval(() => {
      if (this.hasLocal && this.trailing === null) {
        this.write();
      }
    }, Math.min(this.heartbeatMs, Math.max(250, Math.floor(this.timeoutMs / 3))));
    unrefTimer(this.keepAlive);
    return store;
  }

  private disposeStore(): void {
    for (const unsubscribe of this.unsubscribeStore) {
      unsubscribe();
    }
    this.unsubscribeStore = [];
    if (this.keepAlive !== null) {
      clearInterval(this.keepAlive);
      this.keepAlive = null;
    }
    this.store.destroy();
  }

  private clearTrailing(): void {
    if (this.trailing !== null) {
      clearTimeout(this.trailing);
      this.trailing = null;
    }
  }

  private schedulePublish(): void {
    if (this.trailing !== null) {
      // A write is waiting already: it takes the value as it will be then.
      return;
    }
    const wait = this.lastPublishedAt + this.throttleMs - Date.now();
    if (wait <= 0) {
      this.write();
      return;
    }
    this.writeLater(wait);
  }

  private writeLater(wait: number): void {
    this.trailing = setTimeout(() => {
      this.trailing = null;
      if (!this.destroyed) {
        this.write();
      }
    }, wait);
    unrefTimer(this.trailing);
  }

  /**
   * Bring the store to what the local peer is now: its state, or nothing
   * once it left. The store is last-writer-wins on a millisecond clock, so a
   * second write in the millisecond of the previous one would be dropped by
   * the others: it waits for the next millisecond instead.
   */
  private write(): void {
    if (this.destroyed) {
      return;
    }
    if (Date.now() <= this.lastWrittenAt) {
      if (this.trailing === null) {
        this.writeLater(1);
      }
      return;
    }
    if (this.hasLocal) {
      this.publish();
    } else if (this.store.get(this.peerId) !== undefined) {
      this.store.delete(this.peerId);
    }
    // Read after the write: the store's own clock is not ahead of it.
    this.lastWrittenAt = Date.now();
  }

  private publish(): void {
    this.lastPublishedAt = Date.now();
    const user: PresenceUser = {
      id: this.user.id,
      name: this.user.name,
      color: this.user.color,
      ...(this.user.avatarUrl ? { avatarUrl: this.user.avatarUrl } : {}),
    };
    this.store.set(this.peerId, {
      user,
      kind: this.kind,
      selection: (this.selection ?? null) as never,
      focused: this.focused,
      at: this.lastPublishedAt,
    } as never);
  }

  private emit(event: PresenceEvent): void {
    for (const listener of Array.from(this.listeners)) {
      try {
        listener(event);
      } catch (error) {
        // One listener's failure is not the others', nor the store's.
        console.error('[loro-sync] a presence listener threw', error);
      }
    }
  }
}
