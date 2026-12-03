import json
import os

import pytest

from pianosampler.manifest import Manifest, atomic_write_json


def make(tmp_path):
    return Manifest.create(tmp_path / "manifest.json", project="P", fingerprint="f", samplerate=48000, bit_depth=24,
                           mics=["a"], mode="dry_run")


def test_create_and_reload(tmp_path):
    m = make(tmp_path)
    m.add_take({"slot_id": "s1", "files": {"a": "raw/a.wav"}})
    m2 = Manifest.load(tmp_path / "manifest.json")
    assert m2.ok_take("s1")["files"] == {"a": "raw/a.wav"}
    assert m2.done_slot_ids() == {"s1"}


def test_status_change(tmp_path):
    m = make(tmp_path)
    t = m.add_take({"slot_id": "s1", "files": {}})
    m.set_status(t["attempt_id"], "rejected", reason="test")
    assert m.ok_take("s1") is None
    assert Manifest.load(m.path).takes[0]["status"] == "rejected"


def test_atomic_write_leaves_old_file_on_failure(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    atomic_write_json(p, {"v": 1})

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_json(p, {"v": 2})
    monkeypatch.undo()
    assert json.loads(p.read_text()) == {"v": 1}
    assert not [f for f in tmp_path.iterdir() if f.suffix == ".tmp"]


def test_corrupt_manifest_falls_back_to_backup(tmp_path):
    m = make(tmp_path)
    m.add_take({"slot_id": "s1", "files": {}})
    m.add_take({"slot_id": "s2", "files": {}})  # .bak enthält s1
    m.path.write_text("{kaputt")
    m2 = Manifest.load(m.path)
    assert "s1" in m2.done_slot_ids()
    assert m2.data["warnings"]
