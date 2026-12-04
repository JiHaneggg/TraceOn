"""Review packets as content-addressed files for the backend.

The file holds the packet's canonical JSON without packetSha256, and its name is the SHA-256
of those exact bytes. A reader hashes the bytes it read. Parsing and serializing again is not
a check: other JSON writers print small numbers (9.36E-4) and control characters differently.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from uuid import uuid4

import _paths
from corpus import canonical, digest

DEFAULT_DIR = _paths.ROOT / "data" / "agent-packets"
MAX_PACKET_BYTES = 1_000_000
FILE_NAME = re.compile(r"[0-9a-f]{64}\.json")


class PacketFileError(ValueError):
    """The packet cannot be stored or read back safely; the message is a short public code."""


def _no_constant(_):
    raise PacketFileError("packet_not_strict_json")


def packet_bytes(packet, key="packetSha256"):
    """Exactly the bytes that the hash under `key` was computed from (closure records use their own key)."""
    try:
        body = canonical({name: value for name, value in packet.items() if name != key}).encode("utf-8")
    except UnicodeEncodeError:
        raise PacketFileError("packet_not_utf8") from None
    json.loads(body, parse_constant=_no_constant)   # NaN and Infinity are not JSON
    if digest(body) != packet[key]:
        raise PacketFileError("packet_hash_mismatch")
    if len(body) > MAX_PACKET_BYTES:
        raise PacketFileError("packet_too_large")
    return body


def write_packet(packet, directory=DEFAULT_DIR, key="packetSha256"):
    """Write once under the content hash; a reader never sees a half-written file."""
    body, directory = packet_bytes(packet, key), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (packet[key] + ".json")
    if path.exists():
        if path.read_bytes() != body:
            raise PacketFileError("stored_packet_differs")
        return path
    temporary = directory / f".{packet[key]}.{uuid4().hex}.tmp"
    try:
        with temporary.open("xb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def read_packet(path, key="packetSha256"):
    """The same checks a reader has to make; returns the packet with its hash."""
    path = Path(path)
    if not FILE_NAME.fullmatch(path.name):
        raise PacketFileError("invalid_packet_name")
    with path.open("rb") as stream:
        body = stream.read(MAX_PACKET_BYTES + 1)
    if len(body) > MAX_PACKET_BYTES:
        raise PacketFileError("packet_too_large")
    if digest(body) != path.stem:
        raise PacketFileError("packet_hash_mismatch")
    return {**json.loads(body, parse_constant=_no_constant), key: path.stem}
