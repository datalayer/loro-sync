# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The `notebooks` toolset: read and edit a notebook's cells. Nothing here
runs a cell: executing code is the job of a Jupyter MCP server."""

from __future__ import annotations

from typing import Annotated, Any, Dict, Literal, Optional, Sequence, Union

from nbmodel import NotebookModel
from pydantic import Field
from reactor_mcp_server import ToolSpec

from ..__version__ import __version__
from ..protocol import KIND_NOTEBOOK
from .extension import KindExtension, page

RoomId = Annotated[str, Field(description="The notebook's id: the room to work in.")]
CellRef = Annotated[
    Union[int, str],
    Field(description="The cell: its id (a string), or its position from 0 (a number)."),
]


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} more characters]"


def _clip_outputs(outputs: Any, limit: int) -> Any:
    """Outputs with their long strings cut: an image or a long log is not
    what an agent reads a cell for."""
    if isinstance(outputs, str):
        return _clip(outputs, limit)
    if isinstance(outputs, list):
        return [_clip_outputs(each, limit) for each in outputs]
    if isinstance(outputs, dict):
        return {key: _clip_outputs(each, limit) for key, each in outputs.items()}
    return outputs


class NotebooksExtension(KindExtension):
    kind = KIND_NOTEBOOK
    # The Jupyter MCP server names its default toolset, the one on Loro, the
    # same way: a host that loads both offers one toolset, with the tools
    # that run cells in it.
    toolset = "notebooks"
    plugin = "loro-sync-notebooks"
    version = __version__
    model = NotebookModel
    description = "Read and edit a collaborative notebook's cells with the people who have it open (no execution)."
    instructions = (
        "A notebook is a list of cells, each with an id that stays its own while cells move. Read it with "
        "notebook_read, then name a cell by its id. These tools edit cells and do not run them. Every edit "
        "is seen at once by everybody who has the notebook open."
    )

    def tools(self) -> Sequence[ToolSpec]:
        async def read(
            room_id: RoomId,
            offset: Annotated[int, Field(description="The first cell to return, from 0.")] = 0,
            limit: Annotated[int, Field(description="How many cells to return.")] = 20,
            max_source_chars: Annotated[int, Field(description="Sources longer than this are cut.")] = 4000,
        ) -> Dict[str, Any]:
            """Read a notebook's cells, a page at a time, without their outputs.

            Returns `total_cells`, the `cells` of the page (`index`, `id`,
            `cell_type`, `source`, and for a code cell `execution_count` and
            how many `outputs` it has), and `next_offset` when there are more.
            """
            async with self.read(room_id) as session:
                cells = session.model.cells()
                positions = page(len(cells), offset, limit)
                listed = []
                for at in positions:
                    cell = cells[at]
                    entry = {
                        "index": at,
                        "id": cell["id"],
                        "cell_type": cell["cell_type"],
                        "source": _clip(cell["source"], max_source_chars),
                    }
                    if cell["cell_type"] == "code":
                        entry["execution_count"] = cell.get("execution_count")
                        entry["outputs"] = len(cell.get("outputs") or [])
                    listed.append(entry)
                out: Dict[str, Any] = {"total_cells": len(cells), "cells": listed}
                if positions.stop < len(cells):
                    out["next_offset"] = positions.stop
                return out

        async def read_cell(
            room_id: RoomId,
            cell: CellRef,
            include_outputs: Annotated[bool, Field(description="Return a code cell's outputs too.")] = True,
            max_output_chars: Annotated[int, Field(description="Strings of the outputs longer than this are cut.")] = 4000,
        ) -> Dict[str, Any]:
            """Read one cell in full: its source, its metadata, and its outputs.

            Returns `index`, `id`, `cell_type`, `source`, `metadata`, and for
            a code cell `execution_count` and `outputs` (nbformat).
            """
            async with self.read(room_id) as session:
                model = session.model
                found = model.get_cell(cell)
                out = {"index": model.index_of(found["id"]), **found}
                if "outputs" in out:
                    if include_outputs:
                        out["outputs"] = _clip_outputs(out["outputs"], max_output_chars)
                    else:
                        out["outputs"] = len(out["outputs"])
                return out

        async def insert_cell(
            room_id: RoomId,
            source: Annotated[str, Field(description="The cell's source.")] = "",
            cell_type: Annotated[Literal["code", "markdown", "raw"], Field(description="The kind of cell.")] = "code",
            index: Annotated[
                Optional[int], Field(description="The position to insert at, from 0. Omit to append at the end.")
            ] = None,
        ) -> Dict[str, Any]:
            """Insert a cell (it is not run). Returns its `id`, its `index` and `total_cells`."""
            async with self.write(room_id) as session:
                model = session.model
                cell_id = model.insert_cell(index if index is None or index >= 0 else None, source, cell_type)
                session.show({"cell": cell_id})
                return {"id": cell_id, "index": model.index_of(cell_id), "total_cells": len(model)}

        async def delete_cell(room_id: RoomId, cell: CellRef) -> Dict[str, Any]:
            """Delete a cell. Returns the `deleted` cell's id and type, and `total_cells`."""
            async with self.write(room_id) as session:
                model = session.model
                found = model.get_cell(cell)
                model.delete_cell(found["id"])
                return {"deleted": {"id": found["id"], "cell_type": found["cell_type"]}, "total_cells": len(model)}

        async def move_cell(
            room_id: RoomId,
            cell: CellRef,
            to_index: Annotated[int, Field(description="The position it ends at, from 0.")],
        ) -> Dict[str, Any]:
            """Move a cell to another position. Returns its `id`, its new `index` and `total_cells`."""
            async with self.write(room_id) as session:
                model = session.model
                cell_id = model.get_cell(cell)["id"]
                model.move_cell(cell_id, to_index)
                session.show({"cell": cell_id})
                return {"id": cell_id, "index": model.index_of(cell_id), "total_cells": len(model)}

        async def set_cell_source(
            room_id: RoomId,
            cell: CellRef,
            source: Annotated[str, Field(description="The cell's new source, whole.")],
        ) -> Dict[str, Any]:
            """Replace a cell's source. Only what differs is written, so what
            somebody else is typing elsewhere in the cell is kept.

            Returns the cell's `id` and the `length` of its source.
            """
            async with self.write(room_id) as session:
                model = session.model
                cell_id = model.get_cell(cell)["id"]
                model.set_cell_source(cell_id, source)
                session.show({"cell": cell_id})
                return {"id": cell_id, "length": len(model.get_cell_source(cell_id))}

        async def edit_cell_source(
            room_id: RoomId,
            cell: CellRef,
            position: Annotated[int, Field(description="The character index to edit at, from 0.", ge=0)],
            delete: Annotated[int, Field(description="How many characters to remove from there.", ge=0)] = 0,
            insert: Annotated[str, Field(description="The text to insert there.")] = "",
        ) -> Dict[str, Any]:
            """Edit a cell's source in place: at a character index, remove
            some characters and insert some text. For a small change in a
            long cell.

            Returns the cell's `id` and the `length` of its source afterwards.
            """
            async with self.write(room_id) as session:
                model = session.model
                cell_id = model.get_cell(cell)["id"]
                length = len(model.get_cell_source(cell_id))
                if position + delete > length:
                    raise ValueError(f"No characters {position}..{position + delete}; the source has {length}")
                if delete:
                    model.delete_cell_source(cell_id, position, delete)
                if insert:
                    model.insert_cell_source(cell_id, position, insert)
                session.show({"cell": cell_id})
                return {"id": cell_id, "length": length - delete + len(insert)}

        async def get_presence(room_id: RoomId) -> Dict[str, Any]:
            """Who has the notebook open right now.

            Returns `you` (how you show to them), your `access` (`update` or
            `view`) and the `peers`: each one's `user` and `selection` (the
            cell they are in).
            """
            return await self.get_presence(room_id)

        return [
            self.spec("read", read, "Read Notebook", read_only=True),
            self.spec("read_cell", read_cell, "Read Notebook Cell", read_only=True),
            self.spec("insert_cell", insert_cell, "Insert Notebook Cell"),
            self.spec("delete_cell", delete_cell, "Delete Notebook Cell", destructive=True),
            self.spec("move_cell", move_cell, "Move Notebook Cell", idempotent=True),
            self.spec("set_cell_source", set_cell_source, "Set Cell Source", destructive=True, idempotent=True),
            self.spec("edit_cell_source", edit_cell_source, "Edit Cell Source", destructive=True),
            self.spec("get_presence", get_presence, "Who Is In The Notebook", read_only=True),
        ]


__all__ = ["NotebooksExtension"]
