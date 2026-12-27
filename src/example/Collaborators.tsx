/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A stand-in for the `Collaborators` component of `@datalayer/primer-addons`,
 * with the same props, until the release that has it is installed here. This
 * package ships no avatar UI: a host gives the collaborators of a room to
 * that component.
 */

import type { JSX } from 'react';
import { Box } from '@datalayer/primer-addons';

export type CollaboratorItem = {
  id: string;
  name: string;
  color: string;
  avatarUrl?: string;
  focused?: boolean;
  detail?: string;
};

export type CollaboratorsProps = {
  collaborators: CollaboratorItem[];
  max?: number;
  size?: number;
};

const initials = (name: string): string =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? '')
    .join('');

export function Collaborators({ collaborators, max = 5, size = 24 }: CollaboratorsProps): JSX.Element {
  const shown = collaborators.slice(0, max);
  const rest = collaborators.length - shown.length;
  return (
    <Box
      as="ul"
      aria-label="Collaborators"
      style={{ display: 'flex', alignItems: 'center', listStyle: 'none', margin: 0, padding: 0 }}
    >
      {shown.map((collaborator, index) => (
        <Box
          as="li"
          key={collaborator.id}
          title={collaborator.detail ? `${collaborator.name}: ${collaborator.detail}` : collaborator.name}
          style={{
            width: size,
            height: size,
            marginLeft: index === 0 ? 0 : -6,
            borderRadius: '50%',
            border: `2px solid ${collaborator.color}`,
            backgroundColor: 'var(--bgColor-default)',
            color: 'var(--fgColor-default)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: Math.round(size * 0.4),
            fontWeight: 600,
            opacity: collaborator.focused === false ? 0.5 : 1,
            overflow: 'hidden',
          }}
        >
          {collaborator.avatarUrl ? (
            <img src={collaborator.avatarUrl} alt={collaborator.name} width={size} height={size} />
          ) : (
            initials(collaborator.name)
          )}
        </Box>
      ))}
      {rest > 0 && (
        <Box as="li" style={{ marginLeft: 6, fontSize: 12, color: 'var(--fgColor-muted)' }}>
          +{rest}
        </Box>
      )}
    </Box>
  );
}

export default Collaborators;
