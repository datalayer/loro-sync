/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * The playground: one tab per kind of room, each with two peers side by
 * side against the room server on `ws://localhost:3002/<kind>/<id>`.
 *
 * The address bar sets it up: `?ws=` the server, `?room=` the room id,
 * `?panes=1` a single pane (open the page twice instead), `#notebook` the
 * tab, `?mcp` the MCP tools menu of the tab's kind (`?mcp=<url>` for a server
 * elsewhere than http://localhost:3001/mcp).
 */

import type { JSX } from 'react';
import { useEffect, useState } from 'react';
import { Heading, Text, UnderlineNav } from '@primer/react';
import { FileIcon, ProjectIcon, TableIcon, TerminalIcon } from '@primer/octicons-react';
import { Box } from '@datalayer/primer-addons';
import { KINDS, type Kind } from '@datalayer/loro-sync';
import { DocumentExample } from './DocumentExample';
import { InspectorExample } from './InspectorExample';
import { McpToolsMenu } from './McpToolsMenu';
import { NotebookExample } from './NotebookExample';
import { readSettings } from './settings';

const TABS: Array<{ kind: Kind; label: string; icon: typeof FileIcon }> = [
  { kind: 'document', label: 'Document', icon: FileIcon },
  { kind: 'notebook', label: 'Notebook', icon: TerminalIcon },
  { kind: 'deck', label: 'Deck', icon: ProjectIcon },
  { kind: 'spreadsheet', label: 'Spreadsheet', icon: TableIcon },
];

const kindOfHash = (): Kind => {
  const hash = window.location.hash.replace('#', '');
  return (KINDS as readonly string[]).includes(hash) ? (hash as Kind) : 'document';
};

export function Playground(): JSX.Element {
  const settings = readSettings();
  const [kind, setKind] = useState<Kind>(kindOfHash);
  useEffect(() => {
    const onHash = () => setKind(kindOfHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  // The menu needs `loro-sync-mcp-server` running: it is asked for.
  const mcp = new URLSearchParams(window.location.search).has('mcp');

  return (
    <Box style={{ padding: 24, display: 'grid', gap: 16 }}>
      <Box style={{ display: 'grid', gap: 4 }}>
        <Heading as="h1" sx={{ fontSize: 4 }}>
          Loro Sync
        </Heading>
        <Text sx={{ color: 'var(--fgColor-muted)' }}>
          Room <code>{kind}/{settings.room}</code> on <code>{settings.url}</code>. Each pane is its
          own peer: edit in either.
        </Text>
      </Box>
      <UnderlineNav aria-label="Kinds of rooms">
        {TABS.map((tab) => (
          <UnderlineNav.Item
            key={tab.kind}
            href={`#${tab.kind}`}
            icon={tab.icon}
            aria-current={tab.kind === kind ? 'page' : undefined}
            onSelect={(event) => {
              event.preventDefault();
              window.location.hash = tab.kind;
            }}
          >
            {tab.label}
          </UnderlineNav.Item>
        ))}
      </UnderlineNav>
      {mcp && (
        <Box style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <McpToolsMenu kind={kind} room={settings.room} />
        </Box>
      )}
      {kind === 'document' && <DocumentExample settings={settings} />}
      {kind === 'notebook' && <NotebookExample settings={settings} />}
      {(kind === 'deck' || kind === 'spreadsheet') && (
        <InspectorExample key={kind} kind={kind} settings={settings} />
      )}
    </Box>
  );
}

export default Playground;
