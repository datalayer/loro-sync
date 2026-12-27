/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * One peer of a room: the card every tab of the playground puts its editor
 * in, with who the pane is, the room's state and who else is there.
 */

import type { JSX, ReactNode } from 'react';
import { Label, Text } from '@primer/react';
import { Box, Card, useCollaboratorColor } from '@datalayer/primer-addons';
import type { Collaborator, Kind, PresenceUser, Room, SelectionByKind } from '@datalayer/loro-sync';
import { useCollaborators, useRoom } from '@datalayer/loro-sync/react';
import { Collaborators } from './Collaborators';
import { DEV_TOKEN, type PlaygroundSettings } from './settings';

/** A person of the playground with the color the theme picks for their name. */
export function usePlaygroundUser(person: Omit<PresenceUser, 'color'>): PresenceUser {
  const color = useCollaboratorColor(person.name);
  return { ...person, color };
}

export function RoomPane<K extends Kind>({
  kind,
  settings,
  person,
  detail,
  children,
}: {
  kind: K;
  settings: PlaygroundSettings;
  person: Omit<PresenceUser, 'color'>;
  /** Where a collaborator is, in words, from their selection. */
  detail?: (collaborator: Collaborator<SelectionByKind[K]>) => string | undefined;
  children: (room: Room<K>, state: { synced: boolean; readOnly: boolean }) => ReactNode;
}): JSX.Element {
  const user = usePlaygroundUser(person);
  const { room, status, synced, readOnly, error } = useRoom<K>({
    url: settings.url,
    kind,
    id: settings.room,
    token: DEV_TOKEN,
    user,
  });
  const collaborators = useCollaborators(room);
  return (
    <Card style={{ flex: '1 1 480px', minWidth: 0 }}>
      <Card.Header>
        <Box style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <Box
            aria-hidden="true"
            style={{ width: 10, height: 10, borderRadius: '50%', backgroundColor: user.color }}
          />
          <Text sx={{ fontSize: 1, fontWeight: 'semibold' }}>{user.name}</Text>
          <Label variant={synced ? 'success' : status === 'closed' ? 'danger' : 'attention'}>
            {synced ? 'synced' : status}
          </Label>
          {readOnly && <Label variant="secondary">read-only</Label>}
          <Box style={{ marginLeft: 'auto' }}>
            <Collaborators
              collaborators={collaborators.map((collaborator) => ({
                id: collaborator.id,
                name: collaborator.name,
                color: collaborator.color,
                avatarUrl: collaborator.avatarUrl,
                focused: collaborator.focused,
                detail: detail?.(collaborator),
              }))}
            />
          </Box>
        </Box>
      </Card.Header>
      <Card.Content>
        {error && (
          <Text as="p" sx={{ color: 'var(--fgColor-danger)', fontSize: 1 }}>
            {error.code}: {error.message}
          </Text>
        )}
        {room ? children(room, { synced, readOnly }) : null}
      </Card.Content>
    </Card>
  );
}
