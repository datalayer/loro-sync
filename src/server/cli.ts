/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * Run the relay: `tsx src/server/cli.ts [--port 3002] [--host localhost]`.
 */

import { startRelayServer } from './relay';

const argument = (name: string, fallback: string): string => {
  const at = process.argv.indexOf(`--${name}`);
  return at >= 0 && process.argv[at + 1] ? process.argv[at + 1] : fallback;
};

const port = Number(argument('port', process.env.PORT ?? '3002'));
const host = argument('host', process.env.HOST ?? 'localhost');

startRelayServer({ port, host }).then((server) => {
  console.log(`loro-sync relay: ${server.url}/<kind>/<id>`);
});
