# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""Where a room lives, for a caller: configuration, not code.

A `RoomLocator` answers one question, once per session: at which websocket
base URL is this room served, and with which token does this caller join it.

- `DirectLocator`: every room at one URL (a local `loro-sync-ws-server`),
  with a static token or none.
- `DoorLocator`: the room is behind a door. The door is asked over HTTP with
  the caller's credential and answers ``{"endpoint", "kind", "token",
  "access"}``: the websocket base of the rooms and a token that opens this one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import quote, urlsplit


class RoomUnavailable(Exception):
    """The room cannot be located for this caller. The message is for the agent."""


@dataclass(frozen=True)
class RoomLocation:
    """Where to connect: `RoomClient(base_url, kind, room_id, token=token)`."""

    base_url: str
    token: Optional[str] = None


class RoomLocator:
    """Finds the room of a kind and an id, for a caller's credential."""

    async def locate(self, kind: str, room_id: str, credential: Optional[str]) -> RoomLocation:
        raise NotImplementedError

    async def close(self) -> None:
        """Release what the locator holds (an HTTP client)."""


class DirectLocator(RoomLocator):
    """Every room at one websocket URL: ``<websocket_url>/<kind>/<id>``.

    `token` is sent for every caller when given; without one the caller's
    own credential is sent, when it has one.
    """

    def __init__(self, websocket_url: str, token: Optional[str] = None):
        if not websocket_url.startswith(("ws://", "wss://")):
            raise ValueError(f"A websocket URL starts with ws:// or wss://, not {websocket_url!r}")
        self.websocket_url = websocket_url.rstrip("/")
        self.token = token

    async def locate(self, kind: str, room_id: str, credential: Optional[str]) -> RoomLocation:
        return RoomLocation(self.websocket_url, self.token or credential)


# Trades the caller's credential for the one the door accepts.
Exchange = Callable[[str], Awaitable[str]]


class DoorLocator(RoomLocator):
    """Rooms behind a door.

    Args:
        door_url: the door's URL with `{kind}` and `{id}` in it, for instance
            ``https://host/api/spacer/v1/sync/{kind}/{id}``. It is asked with
            ``GET`` and ``Authorization: Bearer <credential>``.
        exchange: trades the caller's credential for the one the door
            accepts (an RFC 8693 exchange, for instance). Without one the
            caller's credential is sent as it is.
        timeout: seconds to wait for the door.

    The door answers ``{"endpoint", "kind", "token", "access"}``. `endpoint`
    is the websocket base of the rooms, up to and excluding ``/<kind>/<id>``:
    an absolute ``ws://`` or ``wss://`` URL, or a path on the door's own
    origin (`ws` for `http`, `wss` for `https`). The room is
    ``<endpoint>/<kind>/<id>?token=<token>``, and only the door's token
    opens it.
    """

    def __init__(
        self,
        door_url: str,
        *,
        exchange: Optional[Exchange] = None,
        timeout: float = 10.0,
        transport: Any = None,
    ):
        if "{kind}" not in door_url or "{id}" not in door_url:
            raise ValueError("A door URL names {kind} and {id}")
        if not door_url.startswith(("http://", "https://")):
            raise ValueError(f"A door URL starts with http:// or https://, not {door_url!r}")
        self.door_url = door_url
        self.exchange = exchange
        self.timeout = timeout
        parts = urlsplit(door_url)
        self.websocket_origin = f"{'wss' if parts.scheme == 'https' else 'ws'}://{parts.netloc}"
        self._transport = transport
        self._http: Any = None

    def _client(self) -> Any:
        if self._http is None:
            import httpx

            # One client, kept: the next door call reuses its connection.
            self._http = httpx.AsyncClient(timeout=self.timeout, transport=self._transport)
        return self._http

    async def locate(self, kind: str, room_id: str, credential: Optional[str]) -> RoomLocation:
        import httpx

        if not credential:
            raise RoomUnavailable(f"This request carried no credential, so the {kind} {room_id} cannot be opened.")
        bearer = await self.exchange(credential) if self.exchange is not None else credential
        url = self.door_url.replace("{kind}", quote(kind, safe="")).replace("{id}", quote(room_id, safe=""))
        try:
            response = await self._client().get(url, headers={"Authorization": f"Bearer {bearer}"})
        except httpx.HTTPError as error:
            raise RoomUnavailable(f"The {kind} {room_id} could not be reached: {type(error).__name__}.") from error
        if response.status_code == 404:
            raise RoomUnavailable(f"No {kind} {room_id}.")
        if response.status_code in (401, 403):
            raise RoomUnavailable(f"You may not open the {kind} {room_id}.")
        if response.status_code >= 400:
            raise RoomUnavailable(f"The {kind} {room_id} could not be opened (the door answered {response.status_code}).")
        answer = response.json()
        endpoint, token = answer.get("endpoint"), answer.get("token")
        if not isinstance(endpoint, str) or not isinstance(token, str) or not token:
            raise RoomUnavailable(f"The door of the {kind} {room_id} answered no endpoint or no token.")
        if answer.get("kind", kind) != kind:
            raise RoomUnavailable(f"{room_id} is a {answer.get('kind')}, not a {kind}.")
        return RoomLocation(self._base_url(endpoint), token)

    def _base_url(self, endpoint: str) -> str:
        if endpoint.startswith("/"):
            endpoint = self.websocket_origin + endpoint
        elif not endpoint.startswith(("ws://", "wss://")):
            raise RoomUnavailable(f"The door answered an endpoint that is no websocket URL: {endpoint!r}.")
        return endpoint.rstrip("/")

    async def close(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()


__all__ = ["DirectLocator", "DoorLocator", "Exchange", "RoomLocation", "RoomLocator", "RoomUnavailable"]
