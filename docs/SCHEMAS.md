# Schemas

What each kind keeps in the room's Loro document. The names are the same in
TypeScript and in Python. The Python package has a model for each
(`DocumentModel`, `DeckModel`, `SpreadsheetModel`, and `nbmodel`'s
`NotebookModel`): see [Python](PYTHON.md#models).

Every room: root `LoroMap` `meta` = `{kind, schema: 1}`. A server may add
`join`, a counter it writes to join the heads of a room that many peers edit
at once (see [Protocol](PROTOCOL.md#kind-and-meta)); it is not content.

## `document`

Root `LoroTree` `document`: one tree node per Lexical node. The tree has one
root node (the Lexical root); children are in document order. Node data:

| Key | Value |
| --- | --- |
| `elementType` | The Lexical node type (`root`, `paragraph`, `text`, …) |
| `lexical` | The node's Lexical JSON, without children and without key |

The server seeds a new room with an empty Lexical state and exports it as
Lexical JSON (no `__key`).

## `spreadsheet`

The schema of `@datalayer/cells`. The server seeds nothing and keeps the
snapshot only: the first client seeds the room, with the workbook it loaded.
Root containers only (two peers creating one nested container at once would
race); `<id>` is a sheet id.

| Container | Type | Holds |
| --- | --- | --- |
| `sheets` | `LoroMovableList` | The sheet ids, in tab order |
| `sheet:<id>` | `LoroMap` | `name`, `frozen`, `dataSource` |
| `rows:<id>`, `cols:<id>` | `LoroMap` | The axis: only what an edit changed. Every index has an implicit id (`b` and the index in base 36) for which nothing is stored; an inserted row or column has an id of its peer (`p<peer>-<counter>`) and an order key between its neighbours' keys; a deleted one is marked deleted |
| `cells:<id>` | `LoroMap` | Keyed `<rowId>.<colId>`: `{"v": value}` or `{"f": formula}`, either with `"s": style` |
| `sizes-rows:<id>`, `sizes-cols:<id>`, `hidden-rows:<id>`, `hidden-cols:<id>`, `merges:<id>`, `charts:<id>`, `code:<id>` | `LoroMap` | What their names say, written by `@datalayer/cells` |

A formula is stored without its `=` and in id form: each reference names
the ids of its column and row (`⟦$col|$row⟧`), so a row inserted above by
another peer moves it and a deleted one turns it into `#REF!`. A formula's
result is computed by each client and is not in the room: in Python,
`SpreadsheetModel.read_range(..., formulas=False)` computes it when it is
read (the `formulas` extra).

The seed is the same whoever writes it, so two clients that find the room
empty in the same instant leave one workbook. For a workbook in the `.cells`
format (`SpreadsheetModel.seed(workbook)` writes what `@datalayer/cells`
does):

- a sheet keeps the id it has in the workbook (`s1` for a new workbook's
  only sheet), pushed onto `sheets`;
- row and column indexes are written under their implicit ids, references
  in id form, a cell's style whole (not its index in the style table);
- a formula's cached value is not written.

Only `sheets` then names each sheet twice. Every reader counts an id once,
and whoever may write deletes the later entries (`SpreadsheetModel.repair`).

## `deck`

The schema of `@datalayer/decks`. The server seeds nothing and keeps the
snapshot only: the first client seeds the room, with the deck it loaded
(`DeckModel.seed(spec)` writes what `@datalayer/decks` does).

Two clients that find the room empty in the same instant each make a root
node. The deck is then the root with the lowest id (lowest peer, then lowest
counter): every reader reads that one and ignores the others, and whoever may
write deletes the others (`DeckModel.repair`). Slides are never doubled.
Components are keyed by name, so the two seeds' components are one set.

| Container | Type | Holds |
| --- | --- | --- |
| `deck` | `LoroTree`, fractional indexes | One root node (see above for two), whose data map has one key, `deck`: the deck's meta. Its children are the slides, in order; a slide's data map is the slide, key by key. A slide's `id` is a plain string, mandatory and unique in the deck |
| `components` | `LoroMap` | One `LoroMap` per component, by name: the component's fields and `order` (components read in ascending `order`, then by name) |

How a value is stored depends on the key it is held under (an element of an
array is held under the key of its array):

| Value | Stored as |
| --- | --- |
| anything under `props`, `visualProps` or `config` | a plain JSON value, whole |
| a string under a prose key (`title`, `items`, `notes`, `code`…: `TEXT_KEYS` in `loro_sync/kinds/deck.py`) | a `LoroText`, so two people typing in it merge |
| an object | a `LoroMap` |
| an array | a `LoroMovableList` |
| any other string, a number, a boolean, null | a plain value |

## `notebook`

The notebook's schema is defined and implemented by
[nbmodel](https://github.com/datalayer/nbmodel) (`nbmodel` in Python, `@datalayer/nbmodel` in TypeScript); it
is repeated here for reference.

Root `LoroTree` `notebook` with one root node, and root `LoroMap` `state`
(for example `document_id`).

Root node data:

| Key | Value |
| --- | --- |
| `nbformat`, `nbformat_minor` | numbers |
| `metadata` | `LoroMap` |

The root's children are the cells, in order. Cell node data:

| Key | Value | Cells |
| --- | --- | --- |
| `id` | The nbformat cell id | all |
| `cell_type` | `code` \| `markdown` \| `raw` | all |
| `source` | `LoroText` | all |
| `metadata` | `LoroMap` | all |
| `attachments` | A plain value | markdown, raw, when present |
| `execution_count` | number or null | code |
| `execution_state` | `idle` \| `running`; stored, not exported to nbformat | code |
| `outputs` | `LoroList` of `LoroMap`; a stream output's `text` is a `LoroText` | code |

The server seeds a new room with an empty notebook (one root, no cell):
`loro_sync.kinds.notebook.NotebookHandler` in Python, the relay in Node.

Text indices: JavaScript counts UTF-16 units, Python Unicode code points. No
index crosses the two here: edits travel as Loro operations, and presence
carries Loro cursors, not offsets.
