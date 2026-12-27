# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Where rooms are kept between two lives of the server.

A room is kept as its Loro snapshot (the history clients still hold, so a
reconnecting client merges cleanly) and, for the kinds that have one, as its
canonical format (Lexical JSON, nbformat), which is what other tools read.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Protocol, Tuple, Union, runtime_checkable

from ..protocol import KIND_NOTEBOOK


@runtime_checkable
class RoomStore(Protocol):
    """Persistence of rooms. Every method is a coroutine and may block on I/O.

    `load_*` return `None` when there is nothing stored. Canonical data is the
    Python object a kind handler imports and exports (a dict).
    """

    async def load_snapshot(self, kind: str, room_id: str) -> Optional[bytes]: ...

    async def save_snapshot(self, kind: str, room_id: str, snapshot: bytes) -> None: ...

    async def load_canonical(self, kind: str, room_id: str) -> Optional[Any]: ...

    async def save_canonical(self, kind: str, room_id: str, data: Any) -> None: ...


class MemoryStore:
    """Keeps rooms in memory: for tests, and for hosts that persist nothing."""

    def __init__(self) -> None:
        self.snapshots: Dict[Tuple[str, str], bytes] = {}
        self.canonicals: Dict[Tuple[str, str], Any] = {}

    async def load_snapshot(self, kind: str, room_id: str) -> Optional[bytes]:
        return self.snapshots.get((kind, room_id))

    async def save_snapshot(self, kind: str, room_id: str, snapshot: bytes) -> None:
        self.snapshots[(kind, room_id)] = snapshot

    async def load_canonical(self, kind: str, room_id: str) -> Optional[Any]:
        return self.canonicals.get((kind, room_id))

    async def save_canonical(self, kind: str, room_id: str, data: Any) -> None:
        self.canonicals[(kind, room_id)] = data


class LocalDirectoryStore:
    """Keeps rooms as files: ``<root>/<kind>/<id>.loro`` for the snapshot and
    ``<root>/<kind>/<id>.json`` (``.ipynb`` for a notebook) for the canonical
    format.

    Files are written to a temporary name and renamed, so a reader never sees
    half a file. File I/O runs in a thread, off the event loop.
    """

    def __init__(self, root: Union[str, os.PathLike] = ".loro-sync"):
        self.root = Path(root)

    def _path(self, kind: str, room_id: str, suffix: str) -> Path:
        for part in (kind, room_id):
            if not part or part.startswith(".") or "/" in part or "\\" in part or "\x00" in part:
                raise ValueError(f"Not a storable name: {part!r}")
        return self.root / kind / f"{room_id}{suffix}"

    @staticmethod
    def _canonical_suffix(kind: str) -> str:
        return ".ipynb" if kind == KIND_NOTEBOOK else ".json"

    @staticmethod
    def _read(path: Path) -> Optional[bytes]:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        return data or None

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    async def load_snapshot(self, kind: str, room_id: str) -> Optional[bytes]:
        return await asyncio.to_thread(self._read, self._path(kind, room_id, ".loro"))

    async def save_snapshot(self, kind: str, room_id: str, snapshot: bytes) -> None:
        await asyncio.to_thread(self._write, self._path(kind, room_id, ".loro"), snapshot)

    async def load_canonical(self, kind: str, room_id: str) -> Optional[Any]:
        path = self._path(kind, room_id, self._canonical_suffix(kind))
        data = await asyncio.to_thread(self._read, path)
        return None if data is None else json.loads(data)

    async def save_canonical(self, kind: str, room_id: str, data: Any) -> None:
        path = self._path(kind, room_id, self._canonical_suffix(kind))
        encoded = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
        await asyncio.to_thread(self._write, path, encoded)
