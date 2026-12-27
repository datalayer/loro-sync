/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import {
  NotebookModel,
  initNotebook,
  type NotebookChangeEvent,
  type NotebookJSON,
} from '@datalayer/nbmodel';
import { joinRoom } from '../../src';
import { startRelayServer, type RelayServer } from '../../src/server';

const NOTEBOOK: NotebookJSON = {
  cells: [
    {
      id: 'intro',
      cell_type: 'markdown',
      source: '# Title\n\nSome *text*.',
      metadata: { tags: ['intro'] },
    },
    {
      id: 'code-1',
      cell_type: 'code',
      source: 'print("hello")\n1 + 1',
      metadata: { collapsed: false },
      execution_count: 3,
      outputs: [
        { output_type: 'stream', name: 'stdout', text: 'hello\n' },
        {
          output_type: 'execute_result',
          execution_count: 3,
          data: { 'text/plain': '2' },
          metadata: {},
        },
      ],
    },
    {
      id: 'raw-1',
      cell_type: 'raw',
      source: 'raw',
      metadata: {},
    },
    {
      id: 'err',
      cell_type: 'code',
      source: '1/0',
      metadata: {},
      execution_count: null,
      outputs: [
        { output_type: 'error', ename: 'ZeroDivisionError', evalue: 'division by zero', traceback: ['line 1'] },
      ],
    },
  ],
  metadata: {
    kernelspec: { name: 'python3', display_name: 'Python 3', language: 'python' },
    language_info: { name: 'python' },
  },
  nbformat: 4,
  nbformat_minor: 5,
};

describe('two peers on a notebook room', () => {
  let server: RelayServer;

  beforeAll(async () => {
    server = await startRelayServer({
      port: 0,
      host: '127.0.0.1',
      seed: (doc, kind) => {
        if (kind === 'notebook') {
          initNotebook(doc, NOTEBOOK);
        }
      },
    });
  });

  afterAll(async () => {
    await server.close();
  });

  it('merge concurrent edits: typing in one cell, cells inserted and moved, outputs streamed', async () => {
    const roomA = joinRoom({ url: server.url, kind: 'notebook', id: 'nb', user: { id: 'a', name: 'A', color: '#111' } });
    const roomB = joinRoom({ url: server.url, kind: 'notebook', id: 'nb', user: { id: 'b', name: 'B', color: '#222' } });
    try {
      await Promise.all([roomA.whenSynced(), roomB.whenSynced()]);
      const a = new NotebookModel(roomA.doc);
      const b = new NotebookModel(roomB.doc);
      expect(a.toJSON()).toEqual(NOTEBOOK);
      expect(b.toJSON()).toEqual(NOTEBOOK);
      // The server seeded one root: neither client wrote another.
      expect(roomA.doc.getTree('notebook').roots()).toHaveLength(1);

      // Both go offline and edit the same things.
      roomA.disconnect();
      roomB.disconnect();
      a.getCell('code-1')!.spliceSource(0, 0, '# from A\n');
      b.getCell('code-1')!.spliceSource(b.getCell('code-1')!.source.length, 0, '\n# from B');
      a.insertCell({ cell_type: 'markdown', id: 'a-cell', source: 'A' }, 0);
      b.insertCell({ cell_type: 'code', id: 'b-cell', source: 'B' });
      a.moveCell('err', 1);
      b.getCell('raw-1')!.setSource('raw, edited by B');
      a.getCell('err')!.appendOutput({ output_type: 'stream', name: 'stdout', text: 'ran on A\n' });
      b.setMetadata('title', 'From B');

      const remoteOnA: NotebookChangeEvent[] = [];
      a.subscribe((event) => {
        if (event.origin === 'remote') {
          remoteOnA.push(event);
        }
      });
      roomA.connect();
      roomB.connect();
      await Promise.all([roomA.whenSynced(), roomB.whenSynced()]);
      await vi.waitFor(() => expect(a.toJSON()).toEqual(b.toJSON()));

      const merged = a.toJSON();
      expect(merged.cells.map((cell) => cell.id)).toEqual([
        'a-cell',
        'err',
        'intro',
        'code-1',
        'raw-1',
        'b-cell',
      ]);
      expect(a.getCell('code-1')!.source).toBe('# from A\nprint("hello")\n1 + 1\n# from B');
      expect(a.getCell('raw-1')!.source).toBe('raw, edited by B');
      expect(b.getCell('err')!.outputs).toEqual([
        NOTEBOOK.cells[3].outputs![0],
        { output_type: 'stream', name: 'stdout', text: 'ran on A\n' },
      ]);
      expect(merged.metadata.title).toBe('From B');
      expect(remoteOnA.length).toBeGreaterThan(0);
      expect(server.relay.getRoom('notebook', 'nb')!.doc.getTree('notebook').roots()).toHaveLength(1);

      // Live: an output streamed on A arrives on B as it grows.
      const cellA = a.getCell('code-1')!;
      cellA.clearOutputs();
      for (const chunk of ['1\n', '2\n', '3\n']) {
        cellA.appendOutput({ output_type: 'stream', name: 'stdout', text: chunk });
      }
      await vi.waitFor(() =>
        expect(b.getCell('code-1')!.outputs).toEqual([
          { output_type: 'stream', name: 'stdout', text: '1\n2\n3\n' },
        ]),
      );
    } finally {
      roomA.close();
      roomB.close();
    }
  });
});
