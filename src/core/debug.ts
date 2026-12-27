/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

let debugEnabled: boolean | undefined;

/** `?debug=true` in the page's URL. Never in a Node process. */
export function isDebugEnabled(): boolean {
  if (typeof window === 'undefined' || !window.location) {
    return false;
  }
  return new URLSearchParams(window.location.search).get('debug') === 'true';
}

/** Console output that is only wanted while debugging. */
export function debugLog(...args: unknown[]): void {
  if (debugEnabled === undefined) {
    debugEnabled = isDebugEnabled();
  }
  if (debugEnabled) {
    console.log(...args);
  }
}
