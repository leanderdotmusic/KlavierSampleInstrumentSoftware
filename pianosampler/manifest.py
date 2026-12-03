"""Manifest: Protokoll aller Takes, atomar nach jedem Take geschrieben.

Ein Slot (Plan-Platz) gilt als erledigt, sobald es einen Take mit Status "ok"
gibt. Verworfene Takes bleiben mit Status "rejected" bzw. "bad" erhalten.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = 1
STATUS_OK = "ok"
STATUS_REJECTED = "rejected"  # verworfen + wiederholt / ersetzt
STATUS_BAD = "bad"  # als schlecht markiert, Slot bleibt offen


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def new_attempt_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def atomic_write_json(path: Path, data: Any, keep_backup: bool = True) -> None:
    """Schreibt erst in eine Temp-Datei im selben Ordner, fsync, dann os.replace.

    Bei Absturz/Stromausfall liegt danach entweder die alte oder die neue Datei
    vollständig vor – nie eine halbe.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=1, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if keep_backup and path.exists():
            shutil.copy2(path, path.with_name(path.name + ".bak"))
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _fsync_dir(d: Path) -> None:
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Manifest:
    def __init__(self, path: Path, data: dict):
        self.path = Path(path)
        self.data = data

    # ---- Laden/Speichern -------------------------------------------------
    @classmethod
    def create(cls, path: Path, *, project: str, fingerprint: str, samplerate: int, bit_depth: int,
               mics: list[str], mode: str) -> "Manifest":
        data = {
            "schema_version": SCHEMA_VERSION,
            "project": project,
            "created": now_iso(),
            "updated": now_iso(),
            "config_fingerprint": fingerprint,
            "samplerate": samplerate,
            "bit_depth": bit_depth,
            "mics": mics,
            "mode": mode,
            "noise_floor_dbfs": {},
            "calibration": None,
            "cursor": None,
            "sessions": [],
            "takes": [],
            "calibration_takes": [],
        }
        m = cls(path, data)
        m.save()
        return m

    @classmethod
    def load(cls, path: Path) -> "Manifest":
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            bak = path.with_name(path.name + ".bak")
            if bak.exists():
                data = json.loads(bak.read_text(encoding="utf-8"))
                data.setdefault("warnings", []).append(f"{now_iso()}: manifest.json defekt ({e}), aus .bak geladen")
            else:
                raise
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"Unbekannte Manifest-Version {data.get('schema_version')}")
        return cls(path, data)

    def save(self) -> None:
        self.data["updated"] = now_iso()
        atomic_write_json(self.path, self.data)

    # ---- Takes -------------------------------------------------------------
    @property
    def takes(self) -> list[dict]:
        return self.data["takes"]

    def add_take(self, record: dict) -> dict:
        record.setdefault("attempt_id", new_attempt_id())
        record.setdefault("status", STATUS_OK)
        self.takes.append(record)
        self.save()
        return record

    def find(self, attempt_id: str) -> Optional[dict]:
        for t in self.takes:
            if t["attempt_id"] == attempt_id:
                return t
        return None

    def ok_take(self, slot_id: str) -> Optional[dict]:
        for t in reversed(self.takes):
            if t["slot_id"] == slot_id and t["status"] == STATUS_OK:
                return t
        return None

    def takes_for(self, slot_id: str) -> list[dict]:
        return [t for t in self.takes if t["slot_id"] == slot_id]

    def done_slot_ids(self) -> set[str]:
        return {t["slot_id"] for t in self.takes if t["status"] == STATUS_OK}

    def set_status(self, attempt_id: str, status: str, moved_files: Optional[dict[str, str]] = None,
                   reason: str = "") -> dict:
        t = self.find(attempt_id)
        if t is None:
            raise KeyError(attempt_id)
        t["status"] = status
        t["status_changed"] = now_iso()
        if reason:
            t["status_reason"] = reason
        if moved_files is not None:
            t["files"] = moved_files
        self.save()
        return t

    # ---- Session-Metadaten ------------------------------------------------
    def set_cursor(self, slot_id: Optional[str], save: bool = True) -> None:
        self.data["cursor"] = slot_id
        if save:
            self.save()

    def start_session(self, mode: str) -> None:
        self.data["sessions"].append({"started": now_iso(), "mode": mode})
        self.save()

    def end_session(self) -> None:
        if self.data["sessions"]:
            self.data["sessions"][-1]["ended"] = now_iso()
            self.save()
