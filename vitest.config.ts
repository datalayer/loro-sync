/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { defineConfig } from 'vitest/config';

// The core, the notebook's room and the relay are tested in Node, without the
// playground's Vite plugins. The Lexical binding's tests run under jest (jsdom).
export default defineConfig({
  test: {
    environment: 'node',
    include: ['__tests__/vitest/**/*.test.ts'],
    testTimeout: 20_000,
  },
});
