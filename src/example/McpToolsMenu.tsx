/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/*
 * Copyright (c) 2021-Present Datalayer, Inc.
 *
 * MIT License
 */

/**
 * A menu of the MCP server's tools for the kind of the current tab, each
 * called on the playground's room.
 *
 * Start the server beside the room server (`npm run server:py:mcp`:
 * `loro-sync-mcp-server` on http://localhost:3001/mcp, its rooms at
 * ws://localhost:3002) and open the playground with `?mcp`. The menu asks
 * the server for the kind's toolset only (`/mcp?only=documents`), lists its
 * tools and calls the chosen one with `room_id` set to the room: the server
 * joins the room as a peer, so what a tool writes shows in both panes.
 * `?mcp=http://host:port/mcp` points it at another server.
 *
 * @module example/McpToolsMenu
 */

import type { JSX } from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ActionList, ActionMenu, Text } from '@primer/react';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import type { Kind } from '@datalayer/loro-sync';

/** Where `npm run server:py:mcp` listens. */
export const DEFAULT_MCP_URL = 'http://localhost:3001/mcp';

/** The toolset of each kind, as the server names them. */
export const TOOLSETS: Record<Kind, string> = {
  document: 'documents',
  deck: 'decks',
  spreadsheet: 'spreadsheets',
  notebook: 'notebooks',
  board: 'boards',
};

type Property = { type?: string; default?: unknown; anyOf?: Array<{ type?: string }> };

interface Tool {
  name: string;
  title?: string;
  description?: string;
  inputSchema: { properties?: Record<string, Property>; required?: string[] };
}

/** What the prompt of a required argument proposes. */
const SUGGESTIONS: Record<string, string> = {
  text: 'Hello from MCP',
  source: "print('Hello from MCP')",
  block: '{"type":"horizontalrule","version":1}',
  slide: '0',
  cell: '0',
  index: '0',
  from_index: '0',
  to_index: '0',
  rows: '[["Hello", 1]]',
  name: 'Sheet2',
  path: '["title"]',
  value: '"Hello from MCP"',
};

function typeOf(property: Property): string | undefined {
  return property.type ?? property.anyOf?.find((each) => each.type && each.type !== 'null')?.type;
}

/**
 * The arguments of a call: `room_id` is the room, a required argument is
 * asked, an optional one is left out so the server uses its default (no
 * `index` appends). Null when the prompt was cancelled.
 */
function argumentsFor(tool: Tool, room: string): Record<string, unknown> | null {
  const properties = tool.inputSchema.properties ?? {};
  const required = tool.inputSchema.required ?? [];
  const args: Record<string, unknown> = {};
  for (const name of required) {
    if (name === 'room_id') {
      args[name] = room;
      continue;
    }
    const property = properties[name] ?? {};
    const type = typeOf(property);
    const answer = window.prompt(`${tool.name}: ${name}`, SUGGESTIONS[name] ?? '');
    if (answer === null) {
      return null;
    }
    if (type === 'integer' || type === 'number') {
      args[name] = Number(answer);
    } else if (type === 'string') {
      args[name] = answer;
    } else {
      // An object, a list, or anything: JSON when it reads as JSON.
      try {
        args[name] = JSON.parse(answer);
      } catch {
        args[name] = answer;
      }
    }
  }
  return args;
}

/** The server's URL with the kind's toolset as its selection. */
function toolsetUrl(base: string, kind: Kind): URL {
  const url = new URL(base);
  url.searchParams.set('only', TOOLSETS[kind]);
  return url;
}

export function McpToolsMenu({ kind, room }: { kind: Kind; room: string }): JSX.Element {
  const base = new URLSearchParams(window.location.search).get('mcp') || DEFAULT_MCP_URL;
  const clientRef = useRef<Client | null>(null);
  const [tools, setTools] = useState<Tool[]>([]);
  const [status, setStatus] = useState<string>('');

  // One client per kind: the selection is in the URL.
  useEffect(() => {
    setTools([]);
    return () => {
      const open = clientRef.current;
      clientRef.current = null;
      void open?.close();
    };
  }, [base, kind]);

  const client = useCallback(async () => {
    if (clientRef.current) {
      return clientRef.current;
    }
    const next = new Client({ name: 'loro-sync-playground', version: '1.0.0' });
    await next.connect(new StreamableHTTPClientTransport(toolsetUrl(base, kind)));
    clientRef.current = next;
    return next;
  }, [base, kind]);

  const refresh = useCallback(async () => {
    try {
      const listed = await (await client()).listTools();
      setTools(listed.tools as Tool[]);
      setStatus(`${listed.tools.length} ${TOOLSETS[kind]} tools at ${base}`);
    } catch (error) {
      clientRef.current = null;
      setStatus(`No MCP server at ${base}: ${String((error as Error).message ?? error)}`);
    }
  }, [client, base, kind]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const invoke = async (tool: Tool) => {
    const args = argumentsFor(tool, room);
    if (args === null) {
      return;
    }
    setStatus(`${tool.name}…`);
    try {
      const result = await (await client()).callTool({ name: tool.name, arguments: args });
      if (result.isError) {
        // The sentence the tool refused with.
        const first = (result.content as Array<{ type: string; text?: string }> | undefined)?.[0];
        setStatus(`${tool.name} failed: ${(first?.text ?? 'no reason given').slice(0, 200)}`);
        return;
      }
      const value = (result.structuredContent as { result?: unknown } | undefined)?.result;
      setStatus(`${tool.name}: ${JSON.stringify(value ?? null).slice(0, 200)}`);
    } catch (error) {
      clientRef.current = null;
      setStatus(`${tool.name} failed: ${String((error as Error).message ?? error)}`);
    }
  };

  return (
    <>
      <ActionMenu onOpenChange={open => open && void refresh()}>
        <ActionMenu.Button>MCP</ActionMenu.Button>
        <ActionMenu.Overlay width="large">
          <ActionList>
            <ActionList.Group>
              <ActionList.GroupHeading>
                Tools on {kind} “{room}”
              </ActionList.GroupHeading>
              {tools.map(tool => (
                <ActionList.Item key={tool.name} onSelect={() => void invoke(tool)}>
                  {tool.title ?? tool.name}
                  <ActionList.Description variant="block">
                    {(tool.description ?? '').split('\n')[0].slice(0, 140)}
                  </ActionList.Description>
                </ActionList.Item>
              ))}
              {tools.length === 0 && <ActionList.Item disabled>No tools — is the MCP server running?</ActionList.Item>}
            </ActionList.Group>
          </ActionList>
        </ActionMenu.Overlay>
      </ActionMenu>
      {status && (
        <Text sx={{ fontSize: 0, color: 'var(--fgColor-muted)' }} data-testid="mcp-status">
          {status}
        </Text>
      )}
    </>
  );
}

export default McpToolsMenu;
