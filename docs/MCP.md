# The MCP server

`loro_sync.mcp` gives an agent tools on the rooms of a loro-sync server: it
reads and edits a document, a deck, a spreadsheet or a notebook while people
have it open. What a tool writes shows in every editor on the room as it
happens, and what the editors write is what the tools read. The agent shows
in the room's presence, where it edits.

It is built on [`reactor_mcp_server`](https://github.com/datalayer/reactor):
one extension per kind, each with a toolset of its own. `loro_sync.mcp` is
the frame they are all written in (`Rooms`, `KindExtension`) and the
notebooks' toolset. The toolset of every other kind ships with the package
that owns the kind, and is installed with it.

| Toolset | Kind | Tools | Ships with |
| --- | --- | --- | --- |
| `documents` | `document` | named `document_*` | `datalayer_docs` |
| `decks` | `deck` | named `deck_*` | `datalayer_decks` |
| `spreadsheets` | `spreadsheet` | named `spreadsheet_*` | `datalayer_cells` |
| `boards` | `board` | named `board_*` | `datalayer_boards` |
| `notebooks` | `notebook` | 8, named `notebook_*` | `loro-sync[mcp]` |

`notebooks` is one toolset. Its tools here edit the notebook in its
Loro room, with the people who have it open, and run nothing (there is no
kernel here). A host that also loads the Jupyter MCP server on Loro, its
default, gets that server's tools in the same toolset, the ones that run
cells on a kernel included. The Jupyter MCP server's Yjs alternative is a
toolset of its own, `notebooks-yjs`, and none of these tools are in it.

## Install and run

```bash
pip install "loro-sync[mcp,formulas]" datalayer_docs datalayer_decks datalayer_cells datalayer_boards

# The rooms: a loro-sync server on ws://localhost:3002
loro-sync-ws-server

# The tools, over streamable HTTP on http://localhost:3001/mcp
loro-sync-mcp-server --websocket-url ws://localhost:3002

# Or over stdio, for a client that spawns the server
loro-sync-mcp-server --transport stdio --websocket-url ws://localhost:3002
```

| Option | Default | |
| --- | --- | --- |
| `--transport` | `streamable-http` | or `stdio` |
| `--host`, `--port`, `--path` | `0.0.0.0`, `3001`, `/mcp` | where the HTTP transport listens |
| `--websocket-url` | `ws://localhost:3002` | where the rooms are served (`LORO_SYNC_WEBSOCKET_URL`) |
| `--token` | none | the token sent to the room server for every caller (`LORO_SYNC_TOKEN`) |
| `--door-url` | none | rooms are behind a door, see below (`LORO_SYNC_DOOR_URL`); not with `--websocket-url` or `--token` |
| `--agent-name` | `Agent` | the name in presence of a caller that brings none (`LORO_SYNC_AGENT_NAME`) |
| `--idle-timeout` | `300` | seconds a room stays open after its last tool call (`LORO_SYNC_IDLE_TIMEOUT`) |
| `--toolsets` | all four | what a client naming no toolset gets: `only=documents,decks`, `without=spreadsheets` |
| `--cors-origin` | any origin | an origin browsers may call from, repeatable; `none` for no CORS |

A client picks its toolsets in the URL, as on any reactor MCP server:

```
http://localhost:3001/mcp                      the four toolsets
http://localhost:3001/mcp?only=documents       the documents' tools only
http://localhost:3001/mcp?without=spreadsheets all but the spreadsheets'
```

## Rooms

Every tool takes `room_id`: the id of the document, deck, spreadsheet or
notebook. The kind is the toolset's, so the room of `document_read` with
`room_id: "abc"` is `document/abc`.

The first call on a room opens it: the server joins the room over one
websocket and waits for its content. Every later call by the same caller
finds the room open: a read answers from the synced document in memory, a
write is one commit sent on the open socket. A room nobody called for the
idle timeout is closed; the next call opens it again. Two callers never share
a socket: each joins with their own access.

A room the caller may only view answers its read tools, and refuses its write
tools with an error that says so; nothing is changed.

A write tool changes the room entirely or not at all. One that fails after
its first edit (the third row of a block of cells holds something that is
not a value) leaves the room as it was: its edits are undone before anything
is sent, and travel with what undoes them in one update, so nobody ever
holds half of a call.

### An empty room

Documents and notebooks are seeded by the room server, so their tools work on
a room nobody opened. A deck or a spreadsheet room starts empty and is seeded
by whoever is first in: the editor writes into it the deck or the workbook it
loaded. The tools do the same when an agent is first in. A call that finds
the room empty asks `Rooms.seed` what the room starts from, writes it the way
the editor does, then goes on; every later call finds the room seeded and
asks nothing.

| `Rooms.seed` | An empty deck or spreadsheet room |
| --- | --- |
| a function `(kind, room_id, caller)` | starts from what it answers: a deck (`{"deck", "slides", "components"}`) or a workbook in the `.cells` format (`{"version": 1, "sheets", "styles"}`), the content the editor would load; `None` for a blank one |
| `blank_seed` | starts blank: a deck with no slide, a workbook with one empty sheet. For rooms whose content is kept nowhere else. `loro-sync-mcp-server` uses it for rooms at a URL |
| not given | is refused, with an error that says to open it in its editor. Behind a door this is what `loro-sync-mcp-server` does: what is saved elsewhere is only known to the deployment, and a blank seed would take its place in every editor |

The seed is the editor's, so an editor that joins later finds its deck or its
workbook and seeds nothing. An editor and an agent that find the room empty
in the same instant both seed it, and the room still holds one deck or one
workbook: a workbook's seed is the same operations whoever writes it (the
workbook's sheet ids, fixed container names, cells under the ids of their
positions), and of two deck roots everybody reads the one with the lowest id.
What is left double (a sheet listed twice, the other deck root) is removed by
the next write tool, as by the editors.

Only a caller who may write seeds. One who may only view an empty room is
told so by the read tools, and refused by the write tools as in any read-only
room; the room stays empty.

### Where rooms live

A `RoomLocator` says where a room is served and with which token the caller
joins it. Two come with the package.

`DirectLocator` (`--websocket-url`): every room at one URL,
`<websocket-url>/<kind>/<id>`. The token is `--token` when given, else the
bearer token of the MCP request, when the host authenticates its callers.

`DoorLocator` (`--door-url`): the rooms are behind a door that decides who
enters. The door's URL names `{kind}` and `{id}`:

```bash
loro-sync-mcp-server --door-url "https://example.com/api/sync/{kind}/{id}"
```

Opening a room asks the door once, `GET` with `Authorization: Bearer <the
caller's token>`. The door answers

```json
{"endpoint": "/api/sync/ws", "kind": "document", "token": "…", "access": "update"}
```

`endpoint` is the websocket base of the rooms, up to and excluding
`/<kind>/<id>`: an absolute `ws://` or `wss://` URL, or a path on the door's
own origin (`ws` for `http`, `wss` for `https`). The room is
`<endpoint>/<kind>/<id>?token=<token>`, and only the door's token opens it.
A `404` from the door is "no such room", a `401` or `403` "you may not open
it".

The door is not asked again while the room stays open. When the socket
closes:

| Close code | |
| --- | --- |
| `1012`, `1013` (the room restarts, try again) | the client reconnects with the same token |
| `4003` (the token is refused: its hour is over) | the next call asks the door for a new token |
| `1008` (the token expired or was revoked) | the client reconnects with its token, the room refuses it (`4003`), and the next call asks the door for a new one |
| `4009` (open elsewhere) | the client keeps trying; a call that finds the room still closed is refused with "open in another mode" |
| `4001`, `4004` (no token, no such kind) | final: the call is refused |

### In another host

The extensions are registered under the `reactor.mcp.extensions` entry
point group (`loro-sync-notebooks`, `datalayer-docs`, `datalayer-decks`,
`datalayer-cells`, `datalayer-boards`), so a reactor MCP host that has their
packages installed discovers them. There they are opt-in (`?only=documents`), and read where the
rooms are from the environment variables above.

A host that locates rooms its own way (its own door, its callers' identity,
its own rules) registers one function under the `loro_sync.mcp.rooms` entry
point group:

```toml
[project.entry-points."loro_sync.mcp.rooms"]
mine = "my_host.rooms:rooms"
```

```python
from loro_sync.mcp import Caller, DoorLocator, Rooms

async def caller() -> Caller:
    identity = ...  # who the current request is for
    return Caller(credential=identity.token, user_id=f"agent:{identity.id}", name=identity.name)

def rooms() -> Rooms:
    return Rooms(
        locator=DoorLocator("https://example.com/api/sync/{kind}/{id}", exchange=my_token_exchange),
        caller=caller,
        admit=my_admission,      # once when a room opens; raises RoomUnavailable to refuse
        authorize=my_rule,       # at every call, in memory; raises to refuse a read or a write
        seed=my_saved_content,   # once when a deck or spreadsheet room is found empty: what it starts from
        catalogue=my_items,      # the items of a kind the caller may open: gives every kind its <kind>_list
        default=False,           # the toolsets are served to the clients that name them
    )
```

The extensions share that one `Rooms`, so a process has one set of open
rooms. Give the agent a `user_id` that is not the person's: peers with one
user id show as one collaborator.

In Python, without entry points:

```python
from reactor_mcp_server import build_host
from reactor_mcp_server.extensions import apps
from loro_sync.mcp import DirectLocator, Rooms, blank_seed, kind_extensions

rooms = Rooms(locator=DirectLocator("ws://localhost:3002"), seed=blank_seed)
# Every kind's toolset installed, on these rooms (`use_rooms(rooms)`, then the entry points).
host = build_host([*kind_extensions(rooms), apps.extension()], name="my-server")
```

`apps` is `reactor_mcp_server.extensions.apps`: the extension that serves the
page of a kind that has one ([A kind's page](#a-kinds-page)).

### A kind's toolset

A package that owns a kind ships its toolset: a `KindExtension` named in the
`reactor.mcp.extensions` entry points. The frame gives it the rooms, the
caller, the session kept per room and caller, and the two blocks a tool is
written in: `read` (the synced document, nothing committed) and `write` (what
the block changes is one Loro update, sent before the tool answers; a block
that raises changes nothing).

```python
from loro_sync.mcp import KindExtension, discover_rooms

class BoardsExtension(KindExtension):
    kind = "board"               # the kind of its rooms
    toolset = "boards"
    plugin = "datalayer-boards"  # the manifest's name, and the entry point's
    version = __version__
    model = BoardModel           # called with the room's LoroDoc and origin=
    seeds = True                 # its clients seed the room: the model has seeded, seed(content), repair()
    description = "Read and edit a board with the people who have it open."

    def tools(self):
        async def move_card(room_id: str, card: str, column: str) -> dict:
            """Move a card to a column. Returns the card's `column` and `position`."""
            async with self.write(room_id) as session:
                return session.model.move_card(card, column)

        return [self.spec("move_card", move_card, "Move Card", idempotent=True), *self.shared()]

def extension() -> BoardsExtension:
    return BoardsExtension(discover_rooms())
```

A tool is named `<kind>_<verb>` (`self.spec`), takes the room's id as
`room_id`, answers a dict and says what it `Returns`. An edit is a small
operation on the room's document (a tree move, a list insert, a text splice),
never the item written again whole. `self.shared()` adds the tools every kind
has: `<kind>_get_presence`, and `<kind>_list` where the deployment has a
`catalogue`. A model refuses with `ValueError`, `KeyError` or `IndexError`:
the agent reads the sentence, and nothing is committed.

### A kind's page

A kind can be drawn in a conversation, by a host of
[MCP Apps](https://github.com/modelcontextprotocol/ext-apps) (specification
2026-01-26). Its package names the package that ships its drawing (`view`)
and offers `<kind>_show`; the frame does the rest:

```python
class BoardsExtension(KindExtension):
    ...
    view = "datalayer_boards"   # datalayer_boards/view/view.js (and view.css), built with the package

    def tools(self):
        async def show(room_id: str):
            """Show a board in the conversation."""
            async with self.read(room_id) as session:
                board = session.model.to_dict()
                return self.shown(
                    f"The board {board['title']} is shown.",  # what the model reads
                    {"board": board},                         # what the page draws
                    {"room_id": room_id},                     # what was asked: the page sends it back to ask again
                )

        return [self.show_spec(show, "Show Board"), *self.shared()]
```

- **The page.** `ui://<plugin>/view.html`, one document
  (`text/html;profile=mcp-app`), written by `loro_sync.mcp.pages`: the kind's
  script and stylesheet, and the lines that speak with the host
  (`ui/initialize`, `ui/notifications/tool-result`, `tools/call`,
  `ui/open-link`, `ui/notifications/size-changed`). It is contributed to the
  foundation's `mcp-apps` extension, which the host loads beside the kind's
  (`reactor_mcp_server.extensions.apps.extension()`): a host without it
  refuses to build a server with a show tool.
- **The tool.** `<kind>_show` is listed with `_meta.ui.resourceUri`. It is a
  read. It answers a sentence (`content`), which is all a model or a host
  without pages needs, and the data the page draws (`structuredContent`).
- **The drawing.** The kind's script sets
  `window.datalayerView = { render(root, data, host) }`. It is called with
  each result: the one the host hands the page, and the one of each call the
  page makes itself (`host.show(changed)`: another page, a refresh; one call
  of `<kind>_show` through the host, checked as any other). Nothing is
  polled, and MCP Apps has no message by which a server tells a page that
  its artifact changed: the page shows what the tool answered, until asked
  again.
- **What the page cannot do.** It holds no token and fetches nothing: no
  origin is declared for it (`_meta.ui.csp` is left out, the restrictive
  default of the specification), and the document carries its own
  `Content-Security-Policy`, which a request must pass too:
  `default-src 'none'`, pictures and fonts from the document itself only,
  no frame, no form, and as scripts the two the frame wrote, named by their
  SHA-256. A script that came in an artifact is not one of them, wherever it
  landed in the page. A kind's drawing writes an artifact's text as text and
  asks the host to open a link (`host.open`: `https`, `http` or `mailto`).

## Tools

Every tool has a title, says what it returns, and carries its annotations
(read-only, destructive, idempotent; none reaches outside the room). Results
are structured: an MCP client reads them in `structuredContent`. A
refusal (no such block, a read-only room, an empty room) is a tool error with
a message for the agent.

Indexes are 0-based. Large reads are paged with `offset` and `limit`, and
answer `next_offset` while there is more.

### `documents`

A block is a top-level node of the document.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `document_read` | `offset=0`, `limit=50`, `format="text"` or `"lexical"` | `total_blocks`, and `blocks`: each with `index`, `type` and `text` (or the Lexical node) |
| `document_read_block` | `index` | the block's `index`, `type`, `text`, and the `block` as Lexical JSON |
| `document_insert_paragraph` | `text`, `index` (omitted: at the end) | the `index` it took, `total_blocks` |
| `document_insert_heading` | `text`, `level=1`, `index` | same |
| `document_insert_quote` | `text`, `index` | same |
| `document_insert_code` | `source`, `language="python"`, `index` | same |
| `document_insert_jupyter_cell` | `source`, `language`, `index` | same |
| `document_insert_block` | `block` (a Lexical node), `index` | same |
| `document_set_block_text` | `index`, `text` | the block's `index`, `type` and new `text` |
| `document_delete_block` | `index` | the `deleted` block's outline, `total_blocks` |
| `document_move_block` | `from_index`, `to_index` | `from_index`, `to_index`, `total_blocks` |
| `document_get_presence` | | who is in the room |

### `decks`

A slide is named by its id or its index. A `path` goes into a slide:
`title`, `items.0`, `columns.1.heading`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `deck_read` | `offset=0`, `limit=50` | the `deck` meta, `total_slides`, the outline of each slide (`index`, `id`, `type`, `title`), the `components` names |
| `deck_read_slide` | `slide` | its `index` and the `slide`, whole |
| `deck_insert_slide` | `slide` (an object with its `type`), `index` | the slide's `id`, `index`, `total_slides` |
| `deck_duplicate_slide` | `slide`, `index` | the copy's `id`, `index`, `total_slides` |
| `deck_delete_slide` | `slide` | the `deleted` slide's outline, `total_slides` |
| `deck_move_slide` | `slide`, `to_index` | the slide's `id`, `index`, `total_slides` |
| `deck_set_slide_field` | `slide`, `path`, `value` | the slide's `id`, the `path`, the `value` now there |
| `deck_delete_slide_field` | `slide`, `path` | the slide's `id`, the `deleted` path |
| `deck_edit_slide_text` | `slide`, `path`, `position`, `delete=0`, `insert=""` | the `text` after the edit |
| `deck_set_meta_field` | `path`, `value` | the `deck` meta |
| `deck_read_component` | `name` | the component: `name`, `code`, `description`, `props` |
| `deck_set_component` | `component` (`name`, `code`, and optionally `description`, `props`) | its `name`, and whether it was `added` or replaced |
| `deck_delete_component` | `name` | the `deleted` name |
| `deck_get_presence` | | who is in the room |

`deck_set_slide_field` changes a text in place (people typing in it keep
their cursor), an object key by key, an array element by element.
`deck_edit_slide_text` splices a text at a position: the edit to prefer in a
text somebody else is typing in.

### `spreadsheets`

A sheet is named by its name or its id (omitted: the first). Cells are named
as in a spreadsheet: `B3`, `A1:C10`. A value is a number, a text, a boolean,
or a formula starting with `=`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `spreadsheet_list_sheets` | | `sheets`: each with `id`, `name`, `used_range` |
| `spreadsheet_read_range` | `sheet`, `range` (omitted: the used range), `formulas=True`, `max_rows=200` | `sheet`, `range`, `rows` (a list of rows of cells), and `next_range` while there is more |
| `spreadsheet_set_cells` | `rows` (a list of rows of values), `top_left="A1"`, `sheet` | `sheet`, the `range` written, the number of `cells` |
| `spreadsheet_insert_rows` | `row` (1-based, as on the sheet), `count=1`, `sheet` | `sheet`, the `rows` inserted (`first`, `count`) |
| `spreadsheet_delete_rows` | `row`, `count=1`, `sheet` | `sheet`, the `deleted` rows (`first`, `count`) |
| `spreadsheet_insert_columns` | `column` (letters), `count=1`, `sheet` | `sheet`, the `columns` inserted (`first`, `count`) |
| `spreadsheet_delete_columns` | `column`, `count=1`, `sheet` | `sheet`, the `deleted` columns (`first`, `count`) |
| `spreadsheet_add_sheet` | `name`, `index` | the sheet's `id`, `name`, the `sheets` in tab order |
| `spreadsheet_rename_sheet` | `sheet`, `name` | the sheet's `id` and `name`; the formulas that name it follow |
| `spreadsheet_get_presence` | | who is in the room |

`null` in `spreadsheet_set_cells` clears a cell and keeps its style.

#### Formulas

A formula reads back as it was typed, moved with the rows and columns
inserted or deleted since, and with its result:

| A cell of `rows` | |
| --- | --- |
| `null`, a number, a text, a boolean | an empty cell, a value |
| `{"formula": "=SUM(B1:B2)", "value": 7.5}` | a formula and its result |
| `{"formula": "=A1/B1", "error": "#DIV/0!"}` | a formula that fails, and how |
| `{"error": "#N/A"}` | a value that is an error |

With `formulas=False` a formula cell is its result alone (`7.5`, or
`{"error": "#DIV/0!"}`).

A result is not in the room: each editor computes its own, and so does the
server, with the [`formulas`](https://pypi.org/project/formulas/) library
(the `formulas` extra; without it, reading a formula cell is an error that
says to install it). Errors are the spreadsheet's: `#DIV/0!`, `#VALUE!`,
`#REF!` (a row, a column or a sheet that is gone), `#NAME?` (a function that
is not computed here), `#CYCLE!` (a formula that reads itself, on every cell
of the cycle), `#ERROR!` (not a formula).

What a read costs:

- Nothing is computed until a cell is read. Reading a formula cell computes
  it and the formula cells it reads, each once, and nothing else of the
  sheet.
- A result is kept for the room, with the cells it read. An edit, by a tool
  or by anybody in the room, drops the results that read the changed cells,
  and those that read them in turn; the others are kept. Rows or columns
  inserted or deleted, a sheet added or renamed, or more than 256 cells
  changed at once drop them all. What is dropped is computed when next read.
- A formula is compiled without its references, so a column filled down with
  one formula is compiled once.
- One call computes at most 20 000 formulas and visits at most 2 000 000
  cells for them; past that it fails and says to read a smaller range. What
  it computed is kept, so the smaller reads go on from there.

What differs from the editor: a formula that returns an array reads as its
first value (nothing spills); a whole column or row (`A:A`) is read up to its
last cell with content; `INDIRECT`, `OFFSET` and the functions that answer a
cell's address (`ROW`, `COLUMN`, `CELL`) read `#NAME?`.

### `notebooks`

A cell is named by its id or its index.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `notebook_read` | `offset=0`, `limit=20`, `max_source_chars=4000` | `total_cells`, and `cells`: each with `index`, `id`, `cell_type`, `source`, `execution_count`, the number of `outputs` |
| `notebook_read_cell` | `cell`, `include_outputs=True`, `max_output_chars=4000` | `index`, `id`, `cell_type`, `source`, `metadata`, and for a code cell `execution_count` and `outputs` |
| `notebook_insert_cell` | `source=""`, `cell_type="code"`, `index` | the cell's `id`, `index`, `total_cells` |
| `notebook_delete_cell` | `cell` | the `deleted` cell (`id`, `cell_type`), `total_cells` |
| `notebook_move_cell` | `cell`, `to_index` | the cell's `id`, `index`, `total_cells` |
| `notebook_set_cell_source` | `cell`, `source` | the cell's `id`, the `length` of its source |
| `notebook_edit_cell_source` | `cell`, `position`, `delete=0`, `insert=""` | the cell's `id`, the `length` of its source after the edit |
| `notebook_get_presence` | | who is in the room |

These tools edit the notebook; they do not run it. Running cells is the
Jupyter MCP server's work, on the notebook's kernel.

### Presence

`<kind>_get_presence` answers `you` (how the agent shows), your `access`
(`update` or `view`), and `peers`: for each other participant its `peer_id`,
`user` (`id`, `name`, `color`), `selection` and `focused`. The selection is
the kind's own: a slide and a path in a deck, a cell in a notebook, a sheet
and its zones in a spreadsheet, an anchor and a focus in a document.

The agent is in the room's presence from its first call, and each write moves
its selection to what it wrote: the slide, the cell, the range.

## What a call costs

| | Network |
| --- | --- |
| The first call on a room | the door, once (when there is one), and one websocket handshake with the room's sync |
| A read | none: the answer is the synced document in memory |
| A write | one Loro commit, sent as one frame on the open socket |
| Any call after the idle timeout | as the first |

Reads are bounded: a page of blocks, slides or cells, a range of at most 5000
cells.
