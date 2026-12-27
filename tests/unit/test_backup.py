"""A backup that was changed or cut off must never be restored as if it were whole."""

import io
import os
import struct

import pytest
from cryptography.exceptions import InvalidTag

from scripts import backup


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("BACKUP_KEY", os.urandom(32).hex())
    monkeypatch.setattr(backup, "CHUNK", 10)


@pytest.mark.req("INFRA-F09")
@pytest.mark.parametrize("size", [0, 1, 10, 25, 30])
def test_what_goes_in_comes_out(tmp_path, size):
    data = os.urandom(size)
    backup.seal(io.BytesIO(data), tmp_path / "x")
    assert b"".join(backup.unseal(tmp_path / "x")) == data
    assert io.BufferedReader(backup.Reader(tmp_path / "x")).read() == data


def pieces(raw):
    out = []
    while raw:
        n = 16 + struct.unpack(">I", raw[:4])[0]
        out.append(raw[:n])
        raw = raw[n:]
    return out


@pytest.mark.req("INFRA-F09")
@pytest.mark.parametrize("damage", ["cut", "swap", "flip", "rename"])
def test_damage_is_noticed(tmp_path, damage):
    path = tmp_path / "x"
    backup.seal(io.BytesIO(os.urandom(30)), path)
    a, b, c = pieces(path.read_bytes())
    path.write_bytes(
        {"cut": a + b, "swap": b + a + c, "flip": a + b + c[:-1] + bytes([c[-1] ^ 1]), "rename": a + b + c}[
            damage
        ]
    )
    if damage == "rename":
        path = path.rename(tmp_path / "y")
    with pytest.raises(InvalidTag):
        list(backup.unseal(path))
