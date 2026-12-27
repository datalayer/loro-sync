/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 * Distributed under the terms of the MIT License.
 */

/**
 * A notebook in its room: the provider that joins the room of a
 * `LoroNotebook` (the shared notebook of `@datalayer/nbmodel/jupyter`), and
 * where that room is on a Jupyter Server or behind a door. The notebook
 * itself, its schema and its CodeMirror binding are `@datalayer/nbmodel`'s.
 */

export {
  LoroNotebookProvider,
  doorRoom,
  jupyterServerRoom,
  roomOfDoor,
  type DoorRoomOptions,
  type JupyterServerRoomOptions,
  type JupyterServerSession,
  type LoroNotebookProviderOptions,
  type NotebookDoorAnswer,
  type NotebookRoomAddress,
  type NotebookRoomResolver,
  type ProviderEvents,
} from './provider';
