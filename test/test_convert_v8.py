from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from v8serialize import loads
from v8serialize.constants import SerializationTag

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not available"
)


def node_serialize(script: str) -> bytes:
    """Run a Node.js script and return the V8 serialized bytes it writes."""
    result = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
    )
    return bytes.fromhex(result.stdout.strip().splitlines()[-1])


def test_real_v8_archive_conversion() -> None:
    data = node_serialize(
        """
        const buffer = Buffer.alloc(0);
        const bytes = new Uint8Array();
        const v8 = require('node:v8');
        const a = new Error('A');
        a.stack = 'A-stack';
        const b = new RangeError('B');
        b.stack = 'B-stack';
        b.cause = a;
        a.cause = b;
        const c = new TypeError('B');
        c.stack = 'B-stack';
        const d = new Error('');
        d.stack = '';
        const e = new Error('E');
        e.stack = 'E-stack';
        e.cause = null;
        const v = v8.serialize([a, [b], [b], c, d, e]);
        console.log(Buffer.from(v).toString('hex'));
        """
    )
    from v8serialize.convert import convert_archive

    converted = convert_archive(data)
    assert converted.changed is False
    assert converted.data == data
    decoded = loads(data)
    assert decoded[0].cause.cause is decoded[0]
