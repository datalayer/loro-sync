/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A raw view of a deck or a spreadsheet room: what the Loro document holds
 * and who is there. Their schemas belong to `@datalayer/decks` and
 * `@datalayer/cells`; this package carries them without reading them, so the
 * playground shows them as JSON and only publishes a presence.
 */

import type { JSX } from 'react';
import { useEffect, useState } from 'react';
import { FormControl, Text, TextInput } from '@primer/react';
import { Box } from '@datalayer/primer-addons';
import type { Room } from '@datalayer/loro-sync';
import { RoomPane } from './RoomPane';
import { PEOPLE, type PlaygroundSettings } from './settings';

type InspectedKind = 'deck' | 'spreadsheet';

const preStyle = {
  margin: 0,
  padding: 8,
  fontSize: 12,
  maxHeight: 320,
  overflow: 'auto',
  background: 'var(--bgColor-muted)',
  borderRadius: 6,
} as const;

/** The document as JSON, read again at most once per frame while it changes. */
function useDocJSON(room: Room): string {
  const [json, setJson] = useState('{}');
  useEffect(() => {
    let frame = 0;
    const read = () => {
      frame = 0;
      setJson(JSON.stringify(room.doc.toJSON(), null, 2));
    };
    read();
    const unsubscribe = room.doc.subscribe(() => {
      if (frame === 0) {
        frame = requestAnimationFrame(read);
      }
    });
    return () => {
      unsubscribe();
      if (frame !== 0) {
        cancelAnimationFrame(frame);
      }
    };
  }, [room]);
  return json;
}

function usePresenceJSON(room: Room): string {
  const [json, setJson] = useState('{}');
  useEffect(() => {
    const read = () => setJson(JSON.stringify(Object.fromEntries(room.presence.states()), null, 2));
    read();
    return room.presence.subscribe(read);
  }, [room]);
  return json;
}

function Inspector<K extends InspectedKind>({ room, kind }: { room: Room<K>; kind: K }): JSX.Element {
  const doc = useDocJSON(room);
  const presence = usePresenceJSON(room);
  const [where, setWhere] = useState('');
  const publish = (value: string) => {
    setWhere(value);
    const selection =
      value === ''
        ? null
        : kind === 'deck'
          ? { slide: value }
          : { sheet: value, zones: [], active: { col: 0, row: 0 } };
    (room as Room<InspectedKind>).presence.setLocal({ selection: selection as never, focused: value !== '' });
  };
  return (
    <Box style={{ display: 'grid', gap: 12 }}>
      <FormControl>
        <FormControl.Label>{kind === 'deck' ? 'Slide I am on' : 'Sheet I am on'}</FormControl.Label>
        <TextInput
          value={where}
          placeholder={kind === 'deck' ? 'slide id' : 'sheet id'}
          onChange={(event) => publish(event.target.value)}
        />
        <FormControl.Caption>Published as this pane's presence selection.</FormControl.Caption>
      </FormControl>
      <Box>
        <Text sx={{ fontSize: 1, fontWeight: 'semibold' }}>Document</Text>
        <Box as="pre" style={preStyle} data-testid={`${kind}-doc`}>
          {doc}
        </Box>
      </Box>
      <Box>
        <Text sx={{ fontSize: 1, fontWeight: 'semibold' }}>Presence</Text>
        <Box as="pre" style={preStyle} data-testid={`${kind}-presence`}>
          {presence}
        </Box>
      </Box>
    </Box>
  );
}

export function InspectorExample({
  kind,
  settings,
}: {
  kind: InspectedKind;
  settings: PlaygroundSettings;
}): JSX.Element {
  return (
    <Box style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
      {PEOPLE.slice(0, settings.panes).map((person) => (
        <RoomPane
          key={`${kind}-${person.id}`}
          kind={kind}
          settings={settings}
          person={person}
          detail={(collaborator) => {
            const selection = collaborator.selection as { slide?: string; sheet?: string } | null;
            return selection?.slide ?? selection?.sheet;
          }}
        >
          {(room) => <Inspector room={room} kind={kind} />}
        </RoomPane>
      ))}
    </Box>
  );
}

export default InspectorExample;
