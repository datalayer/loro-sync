# Changelog

## 2.0.0

The notebook mapping leaves this package: it is
[nbmodel](https://github.com/datalayer/nbmodel) (`nbmodel` on PyPI,
`@datalayer/nbmodel` on npm), which loro-sync now depends on. loro-sync
keeps what knows about rooms. Breaking.

- New dependency: `nbmodel>=2.0.0` (Python) and `@datalayer/nbmodel`
  `^2.0.0` (npm). nbmodel does not depend on loro-sync.
- Removed, now imported from nbmodel: Python `NotebookModel`, `new_cell`,
  `empty_notebook`, `new_cell_id`, `NotebookChange` and the schema's names
  (`from nbmodel import ...`; `loro_sync.NotebookModel` and the model in
  `loro_sync.kinds.notebook` are gone). TypeScript: the entry
  `@datalayer/loro-sync/notebook` (now `@datalayer/nbmodel`), and from
  `@datalayer/loro-sync/jupyter` `LoroNotebook`, its cells, `LoroAwareness`,
  `CellPresence`, `loroBinding`, `loroCursors`, `loroCollaboration` (now
  `@datalayer/nbmodel/jupyter`). `NOTEBOOK_TREE` and `NOTEBOOK_STATE` are no
  longer exported from the root.
- Kept: the `notebook` kind and its room handler
  (`loro_sync.kinds.notebook.NotebookHandler`), the Node relay's notebook
  seed, and `@datalayer/loro-sync/jupyter` with `LoroNotebookProvider`,
  `jupyterServerRoom`, `doorRoom`, `roomOfDoor` and their types.
- The notebook MCP toolset is renamed from `notebooks-sync` to
  `notebooks-loro`: it edits the notebook in its Loro room. It is one
  toolset: a host that also loads the Jupyter MCP server on Loro gets that
  server's tools, the ones that run cells included, under the same name. The
  old name is gone. The entry point `loro-sync-notebooks` and the tools `notebook_*`
  keep their names.
- The optional peer dependencies on CodeMirror, `@jupyter/ydoc`,
  `@jupyterlab/nbformat` and Lumino are nbmodel's.
