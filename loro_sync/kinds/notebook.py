# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The `notebook` kind of a room server: what seeds a notebook's room and
converts it to and from nbformat.

How a notebook is kept in the room's Loro document (the schema, and the
`NotebookModel` that reads and edits it) is the `nbmodel` package's.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from loro import LoroDoc
from nbmodel import NotebookModel, empty_notebook

from ..protocol import KIND_NOTEBOOK, write_meta
from . import KindHandler


class NotebookHandler(KindHandler):
    """Seeds a notebook room and converts it to and from nbformat."""

    kind = KIND_NOTEBOOK
    seeds = True
    canonical = True

    def __init__(self, initial: Optional[Dict[str, Any]] = None):
        self.initial = initial

    def seed(self, doc: LoroDoc) -> None:
        self.import_canonical(doc, self.initial if self.initial is not None else empty_notebook())

    def import_canonical(self, doc: LoroDoc, data: Any) -> None:
        model = NotebookModel(doc)
        with model.batch():
            model.from_dict(data)
            write_meta(doc, KIND_NOTEBOOK)

    def export_canonical(self, doc: LoroDoc) -> Dict[str, Any]:
        return NotebookModel(doc).as_dict()


__all__ = ["NotebookHandler"]
