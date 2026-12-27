/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The playground's entry point: mounts {@link Playground} inside the theme
 * provider.
 *
 * @module demo
 */

import { createRoot } from 'react-dom/client';
import { DatalayerThemeProvider } from '@datalayer/primer-addons';
import { Playground } from './example/Playground';

/** Runtime errors, in Vite's own overlay rather than only in the console. */
const showErrorOverlay = (err: unknown) => {
  const ErrorOverlay = customElements.get('vite-error-overlay');
  if (!ErrorOverlay) {
    return;
  }
  document.body?.appendChild(new ErrorOverlay(err));
};

window.addEventListener('error', showErrorOverlay);
window.addEventListener('unhandledrejection', ({ reason }) =>
  showErrorOverlay(reason),
);

createRoot(document.getElementById('root') as HTMLElement).render(
  <DatalayerThemeProvider colorMode="light">
    <Playground />
  </DatalayerThemeProvider>,
);
