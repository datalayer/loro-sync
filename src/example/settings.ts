/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * What the playground reads from the address bar: `?ws=`, `?room=`, `?panes=`.
 */

import type { PresenceUser } from '@datalayer/loro-sync';

/** The room server `npm run dev` starts (`loro-sync-ws-server`). */
export const DEFAULT_WEBSOCKET_URL = 'ws://localhost:3002';

export const DEFAULT_ROOM = 'playground';

export type PlaygroundSettings = {
  url: string;
  room: string;
  panes: 1 | 2;
};

export function readSettings(): PlaygroundSettings {
  const params = new URLSearchParams(window.location.search);
  return {
    url: params.get('ws') ?? DEFAULT_WEBSOCKET_URL,
    room: params.get('room') ?? DEFAULT_ROOM,
    panes: Number(params.get('panes') ?? '2') === 1 ? 1 : 2,
  };
}

/** The local server asks for no token; a deployment gives one per user. */
export const DEV_TOKEN = 'dev';

/** Who each pane says it is. Two panes are two people, as two browsers would be. */
export const PEOPLE: Array<Omit<PresenceUser, 'color'>> = [
  { id: 'playground-ada', name: 'Ada' },
  { id: 'playground-grace', name: 'Grace' },
];
