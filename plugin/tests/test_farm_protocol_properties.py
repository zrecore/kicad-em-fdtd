"""Property tests of the farm's frames and messages: Hypothesis inside pytest-bdd steps (docs/fuzzing.md).

Each When step runs one property over generated inputs and keeps what it raised; its Then step fails with
Hypothesis's smallest falsifying example. Runs are derandomized (the same inputs every time, no example
database), so the suite stays deterministic and fast: a few hundred examples per property.
"""

import asyncio
import hashlib
import itertools
import json
import os
import struct

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import given as hgiven  # pytest-bdd's `given` is a step decorator
from hypothesis import strategies as st
from pytest_bdd import scenarios, then, when

from emfdtd_plugin.farm import protocol

scenarios("features/farm_protocol_properties.feature")

# Same inputs on every run, no database left behind, no time limit per example (a CI runner can be slow).
PROPERTY = settings(
    max_examples=200,
    derandomize=True,
    database=None,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

JSON_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**64), max_value=2**64)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=16)
)
JSON_VALUES = st.recursive(
    JSON_SCALARS,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=12,
)


def _field(want):
    """A strategy for one field of the type protocol.MESSAGES asks for (a bool is never a number there)."""
    if want is protocol._BOOL:
        return st.booleans()
    if want is protocol._STR:
        return st.text(max_size=40)
    if want is protocol._INT:
        return st.integers(min_value=-(2**63), max_value=2**63)
    if want == protocol._NUM:
        whole = st.integers(min_value=-(2**53), max_value=2**53)
        return whole | st.floats(allow_nan=False, allow_infinity=False)
    if want is protocol._LIST:
        return st.lists(JSON_VALUES, max_size=4)
    return st.dictionaries(st.text(max_size=8), JSON_VALUES, max_size=4)


def _message(kind):
    """A strategy for a valid message of type `kind`: every required field, of its type."""
    fields = {name: _field(want) for name, want in protocol.MESSAGES[kind].items()}
    return st.fixed_dictionaries({"type": st.just(kind), **fields})


MESSAGES = st.sampled_from(sorted(protocol.MESSAGES)).flatmap(_message)


def _frame(body):
    """`body` behind its 4-byte big-endian length, as protocol.encode frames it (no validation)."""
    return struct.pack(">I", len(body)) + body


# Byte streams a peer might send: noise, frames of noise, frames of any JSON, real frames, and frames whose
# length does not match what follows.
STREAMS = st.one_of(
    st.binary(max_size=64),
    st.binary(max_size=64).map(_frame),
    JSON_VALUES.map(lambda v: _frame(json.dumps(v).encode())),
    MESSAGES.map(protocol.encode),
    st.tuples(st.integers(min_value=0, max_value=2**32 - 1), st.binary(max_size=64)).map(
        lambda t: struct.pack(">I", t[0]) + t[1]
    ),
)

# Frame bodies: noise, any JSON value, and valid messages with one field replaced by any JSON value.
BODIES = st.one_of(
    st.binary(max_size=64),
    JSON_VALUES.map(lambda v: json.dumps(v).encode()),
    st.tuples(MESSAGES, st.text(max_size=12), JSON_VALUES).map(
        lambda t: json.dumps({**t[0], t[1]: t[2]}).encode()
    ),
    # a heartbeat whose device list nests 1 to 1500 levels deep: around protocol.MAX_JSON_DEPTH, and past the
    # depth at which a frame decoded but could not safely be serialised again
    st.integers(min_value=1, max_value=1500).map(
        lambda n: ('{"type":"heartbeat","devices":' + "[" * n + "]" * n + "}").encode()
    ),
)

# Blob names: any short text, and the ones a careful peer would try.
NAMES = st.text(max_size=12) | st.sampled_from(
    ["input.json", "a", ".", "..", "...", "../x", "x/y", "-", ".hidden", "a" * 64, "a" * 65, "x\x00y", "con"]
)


def _read(raw):
    """What protocol.read_message makes of `raw` followed by the end of the stream."""

    async def go():
        """Feeds the bytes to a fresh StreamReader (made inside the loop, as Python 3.9 needs) and reads."""
        reader = asyncio.StreamReader()
        reader.feed_data(raw)
        reader.feed_eof()
        return await protocol.read_message(reader)

    return asyncio.run(go())


def _run(ctx, prop):
    """Runs the property `prop`, keeping what it raised for the Then step."""
    ctx["error"] = None
    try:
        prop()
    except Exception as e:  # the property's own assertion, after Hypothesis shrank the example
        ctx["error"] = e


@pytest.fixture
def ctx():
    """What a scenario's steps share."""
    return {}


@when("messages of every type are built from generated field values, framed and read back")
def _round_trip(ctx):
    """Every message type, any field values: framed, read back, compared."""

    @PROPERTY
    @hgiven(MESSAGES)
    def prop(message):
        """A framed message reads back equal (ints and floats survive JSON exactly)."""
        assert _read(protocol.encode(message)) == message

    _run(ctx, prop)


@when("generated byte streams are read as frames")
def _streams(ctx):
    """Any bytes through read_message."""

    @PROPERTY
    @hgiven(STREAMS)
    def prop(raw):
        """A read gives None, a validated message of a known type, or ProtocolError; nothing else."""
        try:
            got = _read(raw)
        except protocol.ProtocolError:
            return
        if got is not None:
            assert got["type"] in protocol.MESSAGES
            assert protocol.validate(got) is got

    _run(ctx, prop)


@when("generated frame bodies, raw bytes and JSON values alike, are decoded")
def _bodies(ctx):
    """Any frame body through decode."""

    @PROPERTY
    @hgiven(BODIES)
    def prop(body):
        """decode gives a validated message no deeper than protocol.MAX_JSON_DEPTH, or ProtocolError; nothing
        else."""
        try:
            got = protocol.decode(body)
        except protocol.ProtocolError:
            return
        assert isinstance(got, dict) and got["type"] in protocol.MESSAGES
        assert protocol.json_depth(got) <= protocol.MAX_JSON_DEPTH
        for field, want in protocol.MESSAGES[got["type"]].items():
            value = got[field]
            assert isinstance(value, want) and (want is protocol._BOOL or not isinstance(value, bool))

    _run(ctx, prop)


@when("generated blob headers and bodies are received into an empty folder")
def _blobs(ctx, tmp_path):
    """Blob headers (as read_message passes them on: validated) and bodies through recv_blob."""
    cases = itertools.count()
    ctx["leftovers"] = []

    @PROPERTY
    @hgiven(
        name=NAMES,
        body=st.binary(max_size=80),
        size_delta=st.sampled_from([0, 0, 0, -1, 1, -1000]),
        honest_hash=st.booleans(),
        extra=st.binary(max_size=8),
    )
    def prop(name, body, size_delta, honest_hash, extra):
        """A stored blob is whole, hashed and under an allowed name inside the folder; a refused one is a
        ProtocolError and leaves no file."""
        dest = tmp_path / f"case{next(cases)}"
        sha = hashlib.sha256(body).hexdigest() if honest_hash else "0" * 64
        header = {"type": "blob_header", "name": name, "bytes": len(body) + size_delta, "sha256": sha}

        async def go():
            """Receives the blob from a fresh StreamReader holding the body and a few more bytes."""
            reader = asyncio.StreamReader()
            reader.feed_data(body + extra)
            reader.feed_eof()
            return await protocol.recv_blob(reader, str(dest), 64, header=header)

        try:
            got_name, size, got_sha = asyncio.run(go())
        except protocol.ProtocolError:
            left = os.listdir(dest) if dest.exists() else []
            if left:
                ctx["leftovers"].append((header, left))
            return
        stored = dest / got_name
        assert got_name == name and protocol.safe_name(name) == name
        assert os.path.dirname(os.path.realpath(stored)) == os.path.realpath(dest)
        assert stored.is_file() and size == stored.stat().st_size <= 64
        assert got_sha == hashlib.sha256(stored.read_bytes()).hexdigest() == sha
        assert sorted(os.listdir(dest)) == [name]

    _run(ctx, prop)


@then("each comes out equal to the message that was sent")
@then("every read ended in a validated message, nothing or a protocol error, and in no other exception")
@then("every decode gave a message of a known type with its fields or a protocol error")
@then("every blob was stored under an allowed name with its size and hash, or refused with a protocol error")
def _held(ctx):
    """The property held for every generated input (else Hypothesis's smallest counterexample is shown)."""
    if ctx["error"] is not None:
        raise ctx["error"]


@then("no decoded message nests deeper than the protocol's limit")
def _depth_held(ctx):
    """The depth assertion is part of the decode property above; this step names it in the scenario."""
    assert ctx["error"] is None


@then("no refused blob left a file behind")
def _no_leftovers(ctx):
    """Every refused blob's folder is empty or absent."""
    assert ctx["leftovers"] == []
