/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A notebook room: two panes, each a list of cells over the notebook model
 * of `@datalayer/loro-sync/notebook`, with who is in which cell. There is no
 * kernel here: "Run" writes what a kernel would, to show outputs and the
 * execution state travelling.
 */

import type { JSX } from 'react';
import { useEffect, useMemo, useReducer } from 'react';
import { Button, IconButton, Label, Text } from '@primer/react';
import {
  ChevronDownIcon,
  ChevronUpIcon,
  PlayIcon,
  PlusIcon,
  TrashIcon,
} from '@primer/octicons-react';
import { Box } from '@datalayer/primer-addons';
import type { Collaborator, NotebookSelection, Room } from '@datalayer/loro-sync';
import { NotebookModel, type NotebookCell } from '@datalayer/loro-sync/notebook';
import { useCollaborators } from '@datalayer/loro-sync/react';
import { RoomPane } from './RoomPane';
import { PEOPLE, type PlaygroundSettings } from './settings';

/** The change between two values of a textarea, as one splice. */
function spliceOf(before: string, after: string): { index: number; remove: number; insert: string } {
  let start = 0;
  const max = Math.min(before.length, after.length);
  while (start < max && before[start] === after[start]) {
    start++;
  }
  let endBefore = before.length;
  let endAfter = after.length;
  while (endBefore > start && endAfter > start && before[endBefore - 1] === after[endAfter - 1]) {
    endBefore--;
    endAfter--;
  }
  return { index: start, remove: endBefore - start, insert: after.slice(start, endAfter) };
}

function CellView({
  model,
  cell,
  index,
  room,
  others,
  readOnly,
}: {
  model: NotebookModel;
  cell: NotebookCell;
  index: number;
  room: Room<'notebook'>;
  others: Collaborator<NotebookSelection>[];
  readOnly: boolean;
}): JSX.Element {
  const isCode = cell.cellType === 'code';
  const here = others.filter((other) => other.peers.some((peer) => peer.selection?.cell === cell.id));
  const publish = (target: HTMLTextAreaElement, focused: boolean) => {
    room.presence.setLocal({
      selection: {
        cell: cell.id,
        anchor: cell.cursorAt(target.selectionStart) ?? undefined,
        focus: cell.cursorAt(target.selectionEnd) ?? undefined,
      },
      focused,
    });
  };
  const run = () => {
    model.transact(() => {
      cell.executionState = 'running';
      cell.clearOutputs();
    });
    cell.appendOutput({ output_type: 'stream', name: 'stdout', text: `ran: ${cell.source.split('\n')[0]}\n` });
    model.transact(() => {
      cell.executionCount = (cell.executionCount ?? 0) + 1;
      cell.executionState = 'idle';
    });
  };
  return (
    <Box
      style={{
        border: '1px solid var(--borderColor-default)',
        borderLeft: `3px solid ${here[0]?.color ?? 'var(--borderColor-default)'}`,
        borderRadius: 6,
        padding: 8,
        display: 'grid',
        gap: 6,
      }}
    >
      <Box style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <Label>{cell.cellType}</Label>
        {isCode && (
          <Text sx={{ fontSize: 0, color: 'var(--fgColor-muted)' }}>
            [{cell.executionState === 'running' ? '*' : (cell.executionCount ?? ' ')}]
          </Text>
        )}
        {here.map((other) => (
          <Label key={other.id} sx={{ borderColor: other.color, color: other.color }}>
            {other.name}
          </Label>
        ))}
        <Box style={{ marginLeft: 'auto', display: 'flex', gap: 2 }}>
          {isCode && (
            <IconButton icon={PlayIcon} aria-label="Run" size="small" variant="invisible" disabled={readOnly} onClick={run} />
          )}
          <IconButton
            icon={ChevronUpIcon}
            aria-label="Move up"
            size="small"
            variant="invisible"
            disabled={readOnly || index === 0}
            onClick={() => model.moveCell(cell.id, index - 1)}
          />
          <IconButton
            icon={ChevronDownIcon}
            aria-label="Move down"
            size="small"
            variant="invisible"
            disabled={readOnly || index === model.length - 1}
            onClick={() => model.moveCell(cell.id, index + 1)}
          />
          <IconButton
            icon={TrashIcon}
            aria-label="Delete cell"
            size="small"
            variant="invisible"
            disabled={readOnly}
            onClick={() => model.deleteCell(cell.id)}
          />
        </Box>
      </Box>
      <textarea
        aria-label={`Source of ${cell.cellType} cell ${index + 1}`}
        value={cell.source}
        readOnly={readOnly}
        rows={Math.max(2, cell.source.split('\n').length)}
        style={{
          width: '100%',
          fontFamily: 'var(--fontStack-monospace, monospace)',
          fontSize: 13,
          border: '1px solid var(--borderColor-muted)',
          borderRadius: 4,
          padding: 6,
          resize: 'vertical',
          background: 'var(--bgColor-default)',
          color: 'var(--fgColor-default)',
        }}
        onChange={(event) => {
          const { index: at, remove, insert } = spliceOf(cell.source, event.target.value);
          cell.spliceSource(at, remove, insert);
        }}
        onSelect={(event) => publish(event.currentTarget, true)}
        onFocus={(event) => publish(event.currentTarget, true)}
        onBlur={(event) => publish(event.currentTarget, false)}
      />
      {isCode && cell.outputCount > 0 && (
        <Box
          as="pre"
          style={{
            margin: 0,
            padding: 6,
            fontSize: 12,
            background: 'var(--bgColor-muted)',
            borderRadius: 4,
            whiteSpace: 'pre-wrap',
          }}
        >
          {cell.outputs
            .map((output) =>
              output.output_type === 'stream' ? String(output.text) : JSON.stringify(output),
            )
            .join('')}
        </Box>
      )}
    </Box>
  );
}

function NotebookPane({
  room,
  synced,
  readOnly,
}: {
  room: Room<'notebook'>;
  synced: boolean;
  readOnly: boolean;
}): JSX.Element {
  const model = useMemo(() => new NotebookModel(room.doc), [room]);
  const [, redraw] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    const unsubscribe = model.subscribe(redraw);
    return () => {
      unsubscribe();
    };
  }, [model]);
  const others = useCollaborators(room);

  if (!synced && model.length === 0) {
    return <Text sx={{ color: 'var(--fgColor-muted)' }}>Waiting for the room…</Text>;
  }
  return (
    <Box style={{ display: 'grid', gap: 8 }}>
      {model.cells.map((cell, index) => (
        <CellView
          key={cell.treeId}
          model={model}
          cell={cell}
          index={index}
          room={room}
          others={others}
          readOnly={readOnly}
        />
      ))}
      <Box style={{ display: 'flex', gap: 8 }}>
        <Button
          leadingVisual={PlusIcon}
          size="small"
          disabled={readOnly}
          onClick={() => model.insertCell({ cell_type: 'code', source: 'print("hello")' })}
        >
          Code
        </Button>
        <Button
          leadingVisual={PlusIcon}
          size="small"
          disabled={readOnly}
          onClick={() => model.insertCell({ cell_type: 'markdown', source: '# Title' })}
        >
          Markdown
        </Button>
      </Box>
    </Box>
  );
}

export function NotebookExample({ settings }: { settings: PlaygroundSettings }): JSX.Element {
  return (
    <Box style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
      {PEOPLE.slice(0, settings.panes).map((person) => (
        <RoomPane
          key={person.id}
          kind="notebook"
          settings={settings}
          person={person}
          detail={(collaborator) =>
            collaborator.selection ? `in cell ${collaborator.selection.cell}` : undefined
          }
        >
          {(room, { synced, readOnly }) => (
            <NotebookPane room={room} synced={synced} readOnly={readOnly} />
          )}
        </RoomPane>
      ))}
    </Box>
  );
}

export default NotebookExample;
