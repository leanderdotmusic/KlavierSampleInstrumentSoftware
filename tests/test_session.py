import json
import os
from collections import namedtuple

import pytest
import soundfile as sf

from pianosampler.conductor import session as S
from pianosampler.conductor.headless import make_dry_backend, run_headless, run_until
from pianosampler.conductor.session import Conductor, SessionError
from pianosampler.plan import build_plan
from pianosampler.speech import Speaker


def conductor(cfg, seed=1, force=False):
    return Conductor(cfg, make_dry_backend(cfg, seed=seed), threaded=False, speaker=Speaker(enabled=False), force=force)


def test_full_dry_run(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg)
    c.shutdown()
    plan = build_plan(cfg)
    assert c.phase == S.DONE
    m = json.loads(c.paths.manifest.read_text())
    ok = [t for t in m["takes"] if t["status"] == "ok"]
    assert {t["slot_id"] for t in ok} == {s.id for s in plan}
    assert m["calibration"] and m["noise_floor_dbfs"]
    t = ok[0]
    for key in ("note", "midi", "layer", "velocity_range", "target_range_db", "rr", "pedal", "files",
                "recorded_at", "peak_dbfs", "rms_dbfs", "status"):
        assert key in t
    for mic, rel in t["files"].items():
        info = sf.info(c.paths.abs(rel))
        assert info.channels == 1 and info.samplerate == 48000 and info.subtype == "PCM_24"
    assert not list(c.paths.root.rglob("*.partial.wav"))
    # Mit kalibriertem simuliertem Spieler sollten fast alle Takes im Ziel liegen
    assert sum(t["target_eval"] == "in" for t in ok) >= 0.7 * len(ok)


def test_resume_after_interruption(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg, max_takes=5)
    c.shutdown()
    done_before = c.manifest.done_slot_ids()
    assert len(done_before) == 5
    c2 = conductor(cfg)
    assert c2.current.id not in done_before
    assert c2.current.id == build_plan(cfg)[5].id
    c2 = run_headless(cfg, conductor=c2, measure_noise=False, calibrate=False)
    assert c2.phase == S.DONE
    assert len(c2.manifest.done_slot_ids()) == len(build_plan(cfg))
    assert len(c2.manifest.data["sessions"]) == 2


def test_repeat_moves_to_rejected(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg, max_takes=1)
    first = c.manifest.takes[0]
    c.repeat()
    assert first["status"] == "rejected"
    assert all("rejected/" in f for f in first["files"].values())
    assert all(c.paths.abs(f).exists() for f in first["files"].values())
    assert c.current.id == first["slot_id"] and c.phase == S.READY
    c.primary()
    run_until(c, lambda: c.phase == S.REVIEW)
    assert c.manifest.ok_take(first["slot_id"])["attempt_id"] != first["attempt_id"]


def test_mark_bad_reopens_slot_and_revisits_at_end(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg, max_takes=1)
    sid = c.manifest.takes[0]["slot_id"]
    c.mark_bad()
    assert c.manifest.takes[0]["status"] == "bad"
    assert c.current.id != sid  # weiter zum nächsten
    c = run_headless(cfg, conductor=c, measure_noise=False, calibrate=False)
    assert c.phase == S.DONE
    assert c.manifest.ok_take(sid) is not None


def test_navigation(small_cfg):
    cfg = small_cfg()
    c = conductor(cfg)
    c.start()
    c.skip()
    assert c.index == 1
    c.back()
    assert c.index == 0
    assert c.goto("E4")
    assert c.current.midi == 64
    assert c.goto("D4")  # nicht gesampelt -> nächstgelegene
    assert c.current.midi in (60, 64)
    assert c.goto("#3") and c.index == 2


def test_abort_mid_take_keeps_partials(small_cfg):
    cfg = small_cfg()
    c = conductor(cfg)
    c.start()
    c.primary()
    c.backend.pump(60)
    c.poll()
    assert c.recorder.busy
    c.abort()
    assert c.phase == S.READY and not c.manifest.takes
    assert list(c.paths.incomplete_dir.iterdir())


def test_crash_recovery(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg, max_takes=2)
    # Absturz simulieren: Take läuft, Programm stirbt (kein shutdown)
    c.primary()
    c.backend.pump(60)
    c.poll()
    assert c.recorder.busy
    # verwaiste Datei ohne Manifest-Eintrag
    orphan = c.paths.root / "raw" / "closeL" / "pedOff" / "orphan.wav"
    sf.write(orphan, [0.0] * 10, 48000)
    c2 = conductor(cfg)
    assert not list((c2.paths.root / "raw").rglob("*.partial.wav"))
    assert list(c2.paths.incomplete_dir.iterdir())
    assert (c2.paths.root / "rejected" / "orphans" / "closeL" / "pedOff" / "orphan.wav").exists()
    assert len(c2.manifest.done_slot_ids()) == 2


def test_missing_files_reopen_slot(small_cfg):
    cfg = small_cfg()
    c = run_headless(cfg, max_takes=1)
    c.shutdown()
    t = c.manifest.takes[0]
    os.remove(c.paths.abs(t["files"]["room"]))
    c2 = conductor(cfg)
    assert c2.manifest.takes[0]["status"] == "rejected"
    assert t["slot_id"] not in c2.manifest.done_slot_ids()  # wird am Planende nachgeholt
    assert "Dateien fehlen" in " ".join(c2.log)
    assert c2.goto("#1") and c2.current.id == t["slot_id"]


def test_config_mismatch_refused(small_cfg):
    cfg = small_cfg()
    conductor(cfg).shutdown()
    cfg2 = small_cfg(dynamics={"layers": 4})
    with pytest.raises(SessionError):
        conductor(cfg2)
    conductor(cfg2, force=True).shutdown()


def test_disk_full_preflight(small_cfg, monkeypatch):
    cfg = small_cfg()
    c = conductor(cfg)
    c.start()
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(S.shutil, "disk_usage", lambda p: Usage(10, 10, 1000))
    c.primary()
    assert c.phase == S.ERROR and "Festplatte" in c.warning
    assert not c.recorder.busy


def test_disk_full_during_take(small_cfg):
    cfg = small_cfg()
    c = conductor(cfg)
    c.start()
    c.primary()
    c.poll()

    class Broken:
        def write(self, *_):
            raise OSError(28, "No space left on device")

        def close(self):
            pass

    c.recorder._writers = [Broken()] * 3
    c.backend.pump(3)
    c.poll()
    assert c.phase == S.ERROR and "Festplatte voll" in c.warning
    assert not c.manifest.takes
    c.primary()  # Fehler quittieren
    assert c.phase == S.READY
