# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Loro calls that can refuse their input.

The loro package raises a bare `BaseException` when bytes do not decode or an
update cannot be applied. That escapes `except Exception`, so the calls that
take bytes from the network or from storage go through here and raise
`LoroError` instead.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar

T = TypeVar("T")


class LoroError(Exception):
    """Loro refused the bytes or the operation."""


def loro_call(function: Callable[..., T], *args: Any) -> T:
    """Call a loro function, turning its bare `BaseException` into `LoroError`."""
    try:
        return function(*args)
    except Exception:
        raise
    except BaseException as error:
        if type(error) is BaseException or type(error).__module__.startswith(
            ("loro", "pyo3")
        ):
            raise LoroError(str(error)) from error
        raise
