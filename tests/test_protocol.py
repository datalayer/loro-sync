# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

import pytest
from loro import LoroDoc, VersionVector

from loro_sync import protocol


def test_frames_are_a_type_byte_and_a_payload():
    frame = protocol.encode(protocol.UPDATE, b"\x01\x02")
    assert frame == b"\x03\x01\x02"
    assert protocol.decode(frame) == (protocol.UPDATE, b"\x01\x02")
    assert protocol.decode(protocol.encode(protocol.PRESENCE_REQUEST)) == (protocol.PRESENCE_REQUEST, b"")


def test_the_message_types_are_the_contract():
    assert (
        protocol.SYNC_REQUEST, protocol.SYNC_SNAPSHOT, protocol.UPDATE, protocol.SYNC_DONE,
        protocol.PRESENCE, protocol.PRESENCE_REQUEST, protocol.PING, protocol.PONG, protocol.ERROR,
        protocol.WELCOME,
    ) == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)
    assert (protocol.CLOSE_NO_TOKEN, protocol.CLOSE_REFUSED, protocol.CLOSE_UNKNOWN_KIND) == (4001, 4003, 4004)
    assert (protocol.CLOSE_TOKEN_EXPIRED, protocol.CLOSE_OPEN_ELSEWHERE) == (1008, 4009)
    assert protocol.FATAL_CLOSE_CODES == {4001, 4003, 4004}
    assert protocol.RENEWABLE_CLOSE_CODES == {1008, 4003}
    assert set(protocol.KINDS) == {"document", "deck", "spreadsheet", "notebook", "board"}


@pytest.mark.parametrize("frame", [b"", b"\x00", b"\x0b", b"\xff\x01", "text"])
def test_what_is_not_a_frame_is_refused(frame):
    with pytest.raises(protocol.ProtocolError):
        protocol.decode(frame)


def test_error_frames_carry_json():
    frame = protocol.encode_error(protocol.ERROR_READ_ONLY, "no")
    assert frame[0] == protocol.ERROR
    assert frame[1:] == b'{"code":"read_only","message":"no"}'
    assert protocol.decode_error(frame[1:]) == ("read_only", "no")
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_error(b"not json")


def test_welcome_frames_carry_json():
    frame = protocol.encode_welcome("view", "notebook")
    assert frame[0] == protocol.WELCOME == 0x0A
    assert frame[1:] == b'{"access":"view","kind":"notebook"}'
    assert protocol.decode(frame) == (protocol.WELCOME, frame[1:])
    assert protocol.decode_welcome(frame[1:]) == ("view", "notebook")
    for bad in (b"not json", b'{"access":"admin","kind":"deck"}', b'{"kind":"deck"}'):
        with pytest.raises(protocol.ProtocolError):
            protocol.decode_welcome(bad)


def test_an_empty_version_is_no_payload_or_the_empty_vector():
    assert protocol.is_empty_version(b"")
    assert protocol.is_empty_version(VersionVector().encode())
    assert protocol.is_empty_version(LoroDoc().oplog_vv.encode())
    doc = LoroDoc()
    doc.get_text("t").insert(0, "a")
    doc.commit()
    assert not protocol.is_empty_version(doc.oplog_vv.encode())


def test_room_urls_round_trip():
    url = protocol.room_url("ws://host:1/api/", "notebook", "a b", "t/k")
    assert url == "ws://host:1/api/notebook/a%20b?token=t%2Fk"
    assert protocol.parse_room_path("/api/notebook/a%20b?token=t%2Fk") == ("notebook", "a b", "t/k")
    assert protocol.parse_room_path("/document/d1") == ("document", "d1", None)
    assert protocol.room_url("ws://h", "deck", "d") == "ws://h/deck/d"
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_room_path("/only")


def test_meta_map():
    doc = LoroDoc()
    assert protocol.read_kind(doc) is None
    protocol.write_meta(doc, "deck")
    doc.commit()
    assert protocol.read_kind(doc) == "deck"
    assert doc.get_map("meta").get_deep_value() == {"kind": "deck", "schema": 1}
