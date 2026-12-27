/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The Node relay, for development and tests. It needs Node (`http`, `ws`)
 * and is never re-exported by the package root: a page must not bundle it.
 */

export {
  ConnectionRefused,
  Relay,
  RelayRoom,
  startRelayServer,
  type RelayAccess,
  type RelayAuthorize,
  type RelayOptions,
  type RelayServer,
} from './relay';
