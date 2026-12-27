# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The notebook kind's room handler, on `nbmodel`'s mapping."""

import pytest
from loro import LoroDoc

from loro_sync import protocol
from loro_sync.kinds import default_handlers
from loro_sync.kinds.notebook import NotebookHandler


NOTEBOOK = {
    "cells": [
        {"id": "md", "cell_type": "markdown", "source": "# Title", "metadata": {"tags": ["intro"]},
         "attachments": {"a.png": {"image/png": "iVBOR"}}},
        {"id": "code", "cell_type": "code", "source": "print('a')\n1+1", "metadata": {"collapsed": False},
         "execution_count": 3,
         "outputs": [
             {"output_type": "stream", "name": "stdout", "text": "a\n"},
             {"output_type": "execute_result", "data": {"text/plain": "2"}, "metadata": {}, "execution_count": 3},
             {"output_type": "error", "ename": "E", "evalue": "v", "traceback": ["l1", "l2"]},
         ]},
        {"id": "raw", "cell_type": "raw", "source": "raw", "metadata": {}},
    ],
    "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}, "language_info": {"name": "python"}},
    "nbformat": 4,
    "nbformat_minor": 5,
}


def test_the_handler_is_the_notebook_kind():
    handler = default_handlers()["notebook"]
    assert handler.kind == "notebook" and handler.seeds and handler.canonical
    doc = LoroDoc()
    handler.import_canonical(doc, NOTEBOOK)
    doc.commit()
    assert handler.export_canonical(doc) == NOTEBOOK
    with pytest.raises(ValueError):
        handler.import_canonical(LoroDoc(), {"cells": "no"})


def test_a_seeded_room_is_an_empty_notebook_that_says_its_kind():
    doc = LoroDoc()
    NotebookHandler().seed(doc)
    doc.commit()
    assert protocol.read_kind(doc) == "notebook"
    assert NotebookHandler().export_canonical(doc) == {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    seeded = LoroDoc()
    NotebookHandler(NOTEBOOK).seed(seeded)
    seeded.commit()
    assert NotebookHandler().export_canonical(seeded) == NOTEBOOK
