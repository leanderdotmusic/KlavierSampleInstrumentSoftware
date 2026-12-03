"""Ablaufsteuerung des Sampling-Dirigenten (ohne UI, gut testbar).

Alle Zustandsänderungen passieren im Haupt-Thread (über poll()). Der
Recorder-Worker meldet nur Ereignisse über eine Queue.
"""
from __future__ import annotations

import os
import queue
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..audio.backend import AudioBackend, AudioEngine
from ..audio.recorder import Recorder, TakeResult, TakeSpec
from ..calibration import IN, LOUD, SOFT, Calibration, build_calibration_plan
from ..config import Config, dump_config
from ..manifest import (
    STATUS_BAD,
    STATUS_OK,
    STATUS_REJECTED,
    Manifest,
    new_attempt_id,
    now_iso,
)
from ..naming import PARTIAL_SUFFIX, SessionPaths
from ..notes import note_to_midi
from ..plan import Slot, build_plan, estimate_slot_seconds
from ..speech import Speaker

# Phasen
SETUP = "setup"  # Sessionstart: Raumton/Kalibrierung anbieten
READY = "ready"  # Slot angezeigt, wartet auf Start
ANNOUNCING = "announcing"  # Start gedrückt, Ansage läuft noch
WAIT_ONSET = "wait_onset"  # scharf – jetzt spielen
RECORDING = "recording"  # Anschlag erkannt, klingt aus
RELEASE_CUE = "release_cue"  # Release-Take: jetzt loslassen
REVIEW = "review"  # Take fertig, Ergebnis wird angezeigt
PAUSED = "paused"
NOISE = "noise"  # Raumton-Messung läuft
DONE = "done"
ERROR = "error"

RECORDING_PHASES = (WAIT_ONSET, RECORDING, RELEASE_CUE, NOISE)


class SessionError(Exception):
    pass


@dataclass
class Snapshot:
    phase: str
    mode: str  # main | calibration
    slot: Optional[Slot]
    next_slot: Optional[Slot]
    index: int
    total: int
    done: int
    eta_s: float
    message: str
    warning: str
    evaluation: Optional[dict]
    target_range: Optional[tuple[float, float]]
    meters_peak: list[float]
    meters_hold: list[float]
    meters_clip: list[bool]
    mics: list[str]
    noise_floor: dict
    has_calibration: bool
    backend_name: str
    slot_status: str  # offen | ok | ok (außerhalb Ziel) ...
    elapsed_s: float = 0.0
    extra: dict = field(default_factory=dict)


class Conductor:
    def __init__(self, cfg: Config, backend: AudioBackend, *, threaded: bool = True,
                 speaker: Optional[Speaker] = None, force: bool = False):
        self.cfg = cfg
        self.backend = backend
        self.paths = SessionPaths.for_config(cfg)
        self.plan: list[Slot] = build_plan(cfg)
        self.main_plan = self.plan
        self.speaker = speaker or Speaker(cfg.speech.enabled, cfg.speech.voice, cfg.speech.rate,
                                           cfg.speech.mode, cfg.speech.volume, cfg.speech.speak_warnings,
                                           cfg.speech.chime_when_silent)
        self.mics = cfg.audio.mics
        ref_idx = [self.mics.index(m) for m in cfg.audio.reference_mics]
        self.recorder = Recorder(cfg.audio.samplerate, len(self.mics), ref_idx, cfg.audio.preroll_s,
                                 cfg.audio.clip_dbfs)
        self.engine = AudioEngine(backend, self.recorder, threaded=threaded)
        self.events: queue.Queue = queue.Queue()
        self.recorder.on_onset = lambda t: self.events.put(("onset", t))
        self.recorder.on_cue = lambda: self.events.put(("cue", None))
        self.recorder.on_done = lambda r: self.events.put(("done", r))
        self.recorder.on_error = lambda e: self.events.put(("error", e))

        self.mode = "main"
        self.index = 0
        self.phase = SETUP
        self.message = ""
        self.warning = ""
        self.evaluation: Optional[dict] = None
        self.last_attempt_id: Optional[str] = None
        self._take_kind: Optional[str] = None  # main | calib | noise
        self._take_slot: Optional[Slot] = None
        self._take_attempt: Optional[str] = None
        self._take_partials: list[Path] = []
        self._take_started = 0.0
        self._pending_arm = False
        self._review_deadline: Optional[float] = None
        self._announced_slot: Optional[str] = None
        self._prev_announced: Optional[Slot] = None
        self._calib_values: list[tuple[int, int, float]] = []
        self._eta_actual = 0.0
        self._eta_est = 0.0
        self._last_commit_t: Optional[float] = None
        self.log: list[str] = []

        self._open_session(force)
        self.calibration = Calibration.load(self.paths.calibration_file)

    # ================================================================ Setup
    def _open_session(self, force: bool) -> None:
        root = self.paths.root
        root.mkdir(parents=True, exist_ok=True)
        fp = self.cfg.fingerprint()
        if self.paths.manifest.exists():
            self.manifest = Manifest.load(self.paths.manifest)
            if self.manifest.data["config_fingerprint"] != fp and not force:
                raise SessionError(
                    "Die Konfiguration passt nicht zur vorhandenen Session (Projektname, Samplerate, Mics, "
                    "Layeranzahl oder Dateischema geändert). Neuer Projektname oder --force verwenden."
                )
            self._recover()
            self._note(f"Session fortgesetzt: {len(self.manifest.done_slot_ids())} Takes vorhanden")
        else:
            self.manifest = Manifest.create(
                self.paths.manifest, project=self.cfg.project.name, fingerprint=fp,
                samplerate=self.cfg.audio.samplerate, bit_depth=self.cfg.audio.bit_depth,
                mics=self.mics, mode=self.cfg.audio.mode,
            )
        self.paths.config_snapshot.write_text(dump_config(self.cfg), encoding="utf-8")
        self.manifest.start_session(self.cfg.audio.mode)
        cursor = self.manifest.data.get("cursor")
        ids = [s.id for s in self.plan]
        start = ids.index(cursor) if cursor in ids else 0
        nxt = self._next_open(start, include_current=True)
        self.index = nxt if nxt is not None else 0
        if nxt is None and self.plan:
            self.phase = DONE

    def _recover(self) -> None:
        """Nach Absturz: Teil-Dateien und verwaiste Dateien sichern, fehlende Dateien erkennen."""
        root = self.paths.root
        moved = 0
        for p in list(root.glob("raw/**/*" + PARTIAL_SUFFIX)) + list(root.glob("calibration/**/*" + PARTIAL_SUFFIX)) \
                + list(root.glob("noise/*" + PARTIAL_SUFFIX)):
            dst = self.paths.incomplete_dir / f"{p.name}.{int(time.time())}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(p, dst)
            moved += 1
        if moved:
            self._warn(f"{moved} unvollständige Teil-Dateien nach rejected/incomplete verschoben")
        referenced = set()
        changed = False
        for t in self.manifest.takes:
            if t["status"] != STATUS_OK:
                continue
            missing = [rel for rel in t["files"].values() if not self.paths.abs(rel).exists()]
            if missing:
                t["status"] = STATUS_REJECTED
                t["status_reason"] = f"Dateien fehlen beim Fortsetzen: {missing}"
                changed = True
                self._warn(f"Take {t['slot_id']}: Dateien fehlen – Slot wird neu aufgenommen")
            else:
                referenced.update(t["files"].values())
        orphans = 0
        for p in root.glob("raw/**/*.wav"):
            if self.paths.rel(p) not in referenced:
                dst = root / "rejected" / "orphans" / p.relative_to(root / "raw")
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, dst)
                orphans += 1
        if orphans:
            self._warn(f"{orphans} Dateien ohne Manifest-Eintrag nach rejected/orphans verschoben")
        if changed:
            self.manifest.save()

    def start(self) -> None:
        self.engine.start()
        if self.phase != DONE:
            if self.manifest.data["noise_floor_dbfs"] and self.manifest.takes:
                self.phase = READY
            else:
                self.phase = SETUP
                self.message = "N = Raumton messen · K = Kalibrieren · Leertaste = Aufnahme starten"
            self._announce_current()

    def shutdown(self) -> None:
        if self.phase in RECORDING_PHASES or self.recorder.busy:
            self._abort_take("Programmende")
        self.speaker.stop()
        try:
            if self.mode == "main" and self.plan:
                self.manifest.set_cursor(self.current.id, save=False)
            self.manifest.end_session()
        finally:
            self.engine.stop()

    # ============================================================ Hilfen
    @property
    def current(self) -> Optional[Slot]:
        return self.plan[self.index] if self.plan and 0 <= self.index < len(self.plan) else None

    def _done_ids(self) -> set[str]:
        return self.manifest.done_slot_ids()

    def _next_open(self, start: int, include_current: bool = False) -> Optional[int]:
        n = len(self.plan)
        first = start if include_current else start + 1
        if self.mode == "calibration":
            return first if first < n else None
        done = self._done_ids()
        for k in range(n):
            i = (first + k) % n
            if self.plan[i].id not in done:
                return i
        return None

    def _note(self, msg: str) -> None:
        self.message = msg
        self.log.append(f"{time.strftime('%H:%M:%S')} {msg}")

    def _warn(self, msg: str) -> None:
        self.warning = msg
        self.log.append(f"{time.strftime('%H:%M:%S')} WARNUNG: {msg}")

    def _announce_current(self) -> None:
        s = self.current
        if s is None or self._announced_slot == s.id:
            return
        self.speaker.announce(s, self._prev_announced)
        self._prev_announced = s
        self._announced_slot = s.id

    def _go(self, index: int) -> None:
        self.index = max(0, min(index, len(self.plan) - 1))
        self.evaluation = None
        self._review_deadline = None
        self.phase = READY
        if self.mode == "main" and self.current:
            self.manifest.set_cursor(self.current.id)
        self._announce_current()

    def _advance(self) -> None:
        if self.mode == "calibration":
            if self.index + 1 < len(self.plan):
                self._go(self.index + 1)
            else:
                self._finish_calibration()
            return
        nxt = self._next_open(self.index)
        if nxt is None:
            self.phase = DONE
            self.evaluation = None
            self._note("Alle Slots aufgenommen! Q = Beenden")
            self.speaker.say("Fertig. Alle Aufnahmen sind im Kasten.")
            return
        if nxt <= self.index:
            self._note("Ende des Plans erreicht – jetzt die offenen bzw. als schlecht markierten Slots")
        self._go(nxt)
        if self.cfg.ui.auto_start:
            self.arm()

    def ref_metric(self, result: TakeResult) -> float:
        ref = [self.mics.index(m) for m in self.cfg.audio.reference_mics]
        vals = result.peak_db if self.cfg.calibration.metric == "peak" else result.attack_rms_db
        return max(vals[i] for i in ref)

    def thresholds(self) -> tuple[float, float]:
        """(onset_db, stop_db) aus Rauschmessung bzw. Defaults."""
        nf = self.manifest.data.get("noise_floor_dbfs") or {}
        refs = [nf[m] for m in self.cfg.audio.reference_mics if m in nf]
        noise = max(refs) if refs else -80.0
        s = self.cfg.silence
        stop_db = max(noise + s.margin_db, s.absolute_floor_dbfs)
        onset_db = max(noise + s.onset_margin_db, stop_db + 10)
        return onset_db, stop_db

    # ============================================================ Befehle
    def primary(self) -> None:
        """Leertaste / Fußschalter: kontextabhängig Start / Stopp / Weiter."""
        if self.phase in (SETUP, READY):
            self.arm()
        elif self.phase in (WAIT_ONSET, RECORDING, RELEASE_CUE):
            self.stop_take()
        elif self.phase == REVIEW:
            self.accept()
        elif self.phase == PAUSED:
            self.resume()
        elif self.phase == ERROR:
            self.warning = ""
            self.phase = READY
        elif self.phase == ANNOUNCING:
            self.speaker.stop()

    def arm(self) -> None:
        if self.phase in RECORDING_PHASES or self.phase in (DONE, ANNOUNCING):
            return
        if self.current is None:
            return
        problem = self._preflight()
        if problem:
            self._error(problem)
            return
        self.warning = ""
        self.evaluation = None
        self._pending_arm = True
        self.phase = ANNOUNCING
        self._note("Ansage läuft …")
        self.poll()

    def _preflight(self) -> str:
        try:
            free = shutil.disk_usage(self.paths.root).free
        except OSError as e:
            return f"Ausgabeordner nicht erreichbar: {e}"
        if free < self.cfg.audio.min_free_disk_gb * 1e9:
            return f"Festplatte fast voll: nur {free / 1e9:.1f} GB frei (Minimum {self.cfg.audio.min_free_disk_gb} GB)"
        if not self.backend.alive:
            return "Audio-Interface nicht verbunden"
        return ""

    def _do_arm(self) -> None:
        self._pending_arm = False
        s = self.current
        attempt = new_attempt_id()
        if self.mode == "calibration":
            partials = [SessionPaths.partial(self.paths.calibration_take_file(self.cfg, s.midi, s.layer, s.rr, m, attempt))
                        for m in self.mics]
            kind = "calib"
        else:
            partials = [SessionPaths.partial(self.paths.take_file(self.cfg, s, m)) for m in self.mics]
            kind = "main"
        onset_db, stop_db = self.thresholds()
        sil = self.cfg.silence
        spec = TakeSpec(
            partial_paths=partials,
            max_length_s=s.max_length_s,
            min_length_s=(s.hold_s + 0.3) if s.articulation == "release" else 0.5,
            auto_stop=sil.auto_stop and kind == "main",
            onset_threshold_db=onset_db,
            stop_threshold_db=stop_db,
            silence_hold_s=sil.hold_s,
            tail_s=sil.tail_s if kind == "main" else 0.0,
            onset_timeout_s=sil.onset_timeout_s,
            cue_after_onset_s=s.hold_s if s.articulation == "release" else None,
            rms_window_s=self.cfg.calibration.rms_window_s,
            subtype="PCM_24" if self.cfg.audio.bit_depth == 24 else "PCM_16",
        )
        try:
            self.recorder.arm(spec)
        except Exception as e:
            self._error(f"Aufnahme konnte nicht starten: {e}")
            return
        self._take_kind, self._take_slot, self._take_attempt = kind, s, attempt
        self._take_partials = partials
        self._take_started = time.monotonic()
        if self._last_commit_t is None:
            self._last_commit_t = time.monotonic()
        self.phase = WAIT_ONSET
        self._note("JETZT SPIELEN")
        self.backend.simulate_play(s.midi, s.play_layer, s.layers_total if s.articulation != "release" else self.cfg.dynamics.layers,
                                   s.pedal, s.hold_s if s.articulation == "release" else None)

    def stop_take(self) -> None:
        if self.phase in (WAIT_ONSET, RECORDING, RELEASE_CUE):
            self.recorder.request_stop()
            self._note("Stopp – Aufnahme wird abgeschlossen …")

    def abort(self) -> None:
        """Esc: laufenden Take verwerfen (Dateien -> rejected/incomplete)."""
        if self.recorder.busy:
            self._abort_take("abgebrochen")
            self.phase = READY

    def _abort_take(self, why: str) -> None:
        paths = self.recorder.abort()
        self.backend.simulate_release()
        for p in paths:
            if p.exists():
                dst = self.paths.incomplete_dir / f"{p.name}.{int(time.time())}"
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, dst)
        self._take_kind = None
        self._note(f"Take {why} – Teil-Dateien in rejected/incomplete")

    def accept(self) -> None:
        if self.phase == REVIEW:
            self._advance()

    def repeat(self) -> None:
        """Letzten Take verwerfen (-> rejected) und denselben Slot neu aufnehmen."""
        if self.phase in RECORDING_PHASES:
            self._abort_take("verworfen")
            self.phase = READY
            self.arm() if self.cfg.ui.auto_start else None
            return
        if self.mode == "calibration":
            if self.phase == REVIEW and self._calib_values:
                self._calib_values.pop()
                self.phase = READY
                self._note("Kalibrier-Anschlag verworfen – nochmal")
            return
        target = self.manifest.find(self.last_attempt_id) if self.last_attempt_id else None
        if target is None or target["status"] != STATUS_OK:
            target = self.manifest.ok_take(self.current.id) if self.current else None
        if target is None:
            self._note("Nichts zu wiederholen")
            return
        self._reject(target, STATUS_REJECTED, "wiederholt")
        idx = [s.id for s in self.plan].index(target["slot_id"])
        self._announced_slot = None
        self._go(idx)
        self._note("Letzter Take verworfen – bitte wiederholen")
        if self.cfg.ui.auto_start:
            self.arm()

    def mark_bad(self) -> None:
        """Letzten Take als schlecht markieren (-> rejected); Slot bleibt offen und kommt am Ende wieder."""
        if self.mode != "main" or self.phase in RECORDING_PHASES:
            return
        target = self.manifest.find(self.last_attempt_id) if self.last_attempt_id else None
        if target is None or target["status"] != STATUS_OK:
            self._note("Kein Take zum Markieren")
            return
        self._reject(target, STATUS_BAD, "als schlecht markiert")
        self._note(f"{target['note']} {target['dynamic']} rr{target['rr']} als schlecht markiert – wird später nachgeholt")
        self.last_attempt_id = None
        if self.phase == REVIEW:
            self._advance()

    def back(self) -> None:
        if self.phase in RECORDING_PHASES:
            return
        self._go(self.index - 1)

    def skip(self) -> None:
        if self.phase in RECORDING_PHASES:
            return
        self._go(self.index + 1 if self.index + 1 < len(self.plan) else 0)

    def goto(self, target: str) -> bool:
        """Sprung zu einer Note ('C4', 'F#2', 60) oder Plan-Position ('#123')."""
        if self.phase in RECORDING_PHASES:
            return False
        target = target.strip()
        if target.startswith("#") and target[1:].isdigit():
            self._go(int(target[1:]) - 1)
            return True
        try:
            midi = note_to_midi(target)
        except ValueError:
            self._warn(f"Unbekanntes Ziel {target!r}")
            return False
        candidates = [i for i, s in enumerate(self.plan) if s.midi == midi]
        if not candidates:
            # nächstgelegene gesampelte Note
            nearest = min(self.plan, key=lambda s: abs(s.midi - midi))
            candidates = [i for i, s in enumerate(self.plan) if s.midi == nearest.midi]
        done = self._done_ids()
        open_c = [i for i in candidates if self.plan[i].id not in done]
        self._go(open_c[0] if open_c else candidates[0])
        return True

    def pause(self) -> None:
        if self.phase == PAUSED:
            self.resume()
            return
        if self.recorder.busy:
            self._abort_take("durch Pause abgebrochen")
        self.phase = PAUSED
        self._note("PAUSE – Leertaste oder P zum Fortsetzen")

    def resume(self) -> None:
        if self.phase == PAUSED:
            self.phase = READY
            self._note("")
            self._last_commit_t = None  # Pausenzeit nicht in die Restzeit-Schätzung

    # ---------------------------------------------------------- Raumton
    def measure_noise(self, seconds: float = 5.0) -> None:
        if self.phase in RECORDING_PHASES or self.recorder.busy:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        partials = [self.paths.noise_dir / f"noise_{stamp}_{m}{PARTIAL_SUFFIX}" for m in self.mics]
        spec = TakeSpec(partial_paths=partials, fixed_length_s=seconds, auto_stop=False,
                        subtype="PCM_24" if self.cfg.audio.bit_depth == 24 else "PCM_16")
        self.recorder.arm(spec)
        self._take_kind = "noise"
        self._take_partials = partials
        self.phase = NOISE
        self._note(f"RUHE BITTE – Raumton wird {seconds:.0f} s gemessen …")

    # ---------------------------------------------------------- Kalibrierung
    def start_calibration(self) -> None:
        if self.phase in RECORDING_PHASES or self.mode == "calibration":
            return
        c = self.cfg.calibration
        self.plan = build_calibration_plan(c.anchor_notes, self.cfg.dynamics.layers, self.cfg.dynamics.names,
                                           c.takes_per_layer)
        self.mode = "calibration"
        self._calib_values = []
        self._announced_slot = None
        self._prev_announced = None
        self._main_index = self.index
        self._go(0)
        self._note("KALIBRIERUNG: pro Layer ein paar Anschläge in der angezeigten Dynamik")

    def cancel_calibration(self) -> None:
        if self.mode != "calibration":
            return
        if self.recorder.busy:
            self._abort_take("abgebrochen")
        self._leave_calibration()
        self._note("Kalibrierung abgebrochen")

    def _leave_calibration(self) -> None:
        self.mode = "main"
        self.plan = self.main_plan
        self._announced_slot = None
        self._prev_announced = None
        self._go(getattr(self, "_main_index", 0))

    def _finish_calibration(self) -> None:
        c = self.cfg.calibration
        try:
            cal = Calibration.from_measurements(self._calib_values, self.cfg.dynamics.layers, c.metric, c.tolerance_db)
        except ValueError as e:
            self._error(str(e))
            return
        cal.save(self.paths.calibration_file)
        self.manifest.data["calibration"] = cal.to_dict()
        self.manifest.save()
        self.calibration = cal
        self._leave_calibration()
        if cal.warnings:
            self._warn(" | ".join(cal.warnings))
        self._note("Kalibrierung gespeichert – Zielbereiche aktiv")

    # ============================================================ Ereignisse
    def poll(self) -> None:
        """Regelmäßig aus dem Haupt-Thread aufrufen (UI-Timer / Headless-Schleife)."""
        if not self.engine.threaded:
            self.engine.process_pending()
        if self.engine.error:
            e, self.engine.error = self.engine.error, None
            self._error(f"Audiofehler: {e}")
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "onset":
                if self.phase == WAIT_ONSET:
                    self.phase = RECORDING
                    s = self._take_slot
                    if s and s.articulation == "release":
                        self._note(f"HALTEN … ({s.hold_s:.1f} s)")
                    else:
                        self._note("Anschlag erkannt – ausklingen lassen …")
            elif kind == "cue":
                self.phase = RELEASE_CUE
                self._note("JETZT LOSLASSEN")
            elif kind == "done":
                self._on_done(payload)
            elif kind == "error":
                self._on_record_error(payload)
        if self.phase == ANNOUNCING and self._pending_arm and not self.speaker.busy:
            self._do_arm()
        if self.phase == REVIEW and self._review_deadline and time.monotonic() >= self._review_deadline:
            self._review_deadline = None
            self._advance()

    def _error(self, msg: str) -> None:
        self.phase = ERROR
        self._pending_arm = False
        self._warn(msg)
        self.speaker.alert("Achtung, Fehler")

    def _on_record_error(self, e: Exception) -> None:
        # Teil-Dateien sichern
        for p in self._take_partials:
            if p.exists():
                dst = self.paths.incomplete_dir / f"{p.name}.{int(time.time())}"
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(p, dst)
                except OSError:
                    pass
        self._take_kind = None
        msg = str(e)
        if isinstance(e, OSError) and getattr(e, "errno", None) == 28:
            msg = "Festplatte voll! Take wurde abgebrochen."
        self._error(f"Schreibfehler: {msg}")

    def _on_done(self, r: TakeResult) -> None:
        kind, slot, attempt = self._take_kind, self._take_slot, self._take_attempt
        self._take_kind = None
        if kind == "noise":
            self._finish_noise(r)
            return
        if kind is None:
            return
        if r.stop_reason == "no_onset":
            for p in r.partial_paths:
                if p.exists():
                    dst = self.paths.incomplete_dir / f"{p.name}.{int(time.time())}"
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(p, dst)
            self.phase = READY
            self._warn("Kein Anschlag erkannt – Take verworfen. Leertaste zum Neustart.")
            return
        if slot.articulation != "release":
            self.backend.simulate_release()
        value = self.ref_metric(r)
        if kind == "calib":
            self._commit_calibration(slot, attempt, r, value)
            return
        self._commit_main(slot, attempt, r, value)

    def _finish_noise(self, r: TakeResult) -> None:
        nf = {}
        for i, m in enumerate(self.mics):
            final = r.partial_paths[i].with_name(r.partial_paths[i].name.replace(PARTIAL_SUFFIX, ".wav"))
            os.replace(r.partial_paths[i], final)
            nf[m] = round(r.rms_db[i], 2)
        self.manifest.data["noise_floor_dbfs"] = nf
        self.manifest.data.setdefault("noise_measurements", []).append({"time": now_iso(), "rms_dbfs": nf})
        self.manifest.save()
        onset, stop = self.thresholds()
        self.phase = READY
        self._note(f"Raumton gemessen. Stille-Schwelle {stop:.1f} dBFS, Anschlag ab {onset:.1f} dBFS")
        loud = [m for m, v in nf.items() if v > -50]
        if loud:
            self._warn(f"Rauschpegel hoch bei {', '.join(loud)} (> -50 dBFS) – Gain/Störquellen prüfen")

    @staticmethod
    def _fsync_file(p: Path) -> None:
        try:
            with open(p, "rb") as f:
                os.fsync(f.fileno())
        except OSError:
            pass

    def _commit_main(self, slot: Slot, attempt: str, r: TakeResult, value: float) -> None:
        # 1) Vorhandenen ok-Take dieses Slots ersetzen (-> rejected)
        old = self.manifest.ok_take(slot.id)
        if old is not None:
            self._reject(old, STATUS_REJECTED, "ersetzt durch neuen Take", save=False)
        # 2) Teil-Dateien umbenennen
        files = {}
        for i, m in enumerate(self.mics):
            final = self.paths.take_file(self.cfg, slot, m)
            self._fsync_file(r.partial_paths[i])
            os.replace(r.partial_paths[i], final)
            files[m] = self.paths.rel(final)
        # 3) Bewertung
        evaluation = self._evaluate(slot, value, r)
        rec = {
            "attempt_id": attempt,
            "slot_id": slot.id,
            **slot.to_dict(),
            "velocity_range": [slot.vel_lo, slot.vel_hi],
            "files": files,
            "recorded_at": now_iso(),
            "mode": self.cfg.audio.mode,
            "duration_s": round(r.duration_s, 3),
            "onset_s": None if r.onset_s is None else round(r.onset_s, 4),
            "cue_s": None if r.cue_s is None else round(r.cue_s, 4),
            "stop_reason": r.stop_reason,
            "peak_dbfs": {m: round(r.peak_db[i], 2) for i, m in enumerate(self.mics)},
            "rms_dbfs": {m: round(r.rms_db[i], 2) for i, m in enumerate(self.mics)},
            "attack_rms_dbfs": {m: round(r.attack_rms_db[i], 2) for i, m in enumerate(self.mics)},
            "clipped": {m: r.clipped[i] for i, m in enumerate(self.mics)},
            "ref_metric": self.cfg.calibration.metric,
            "ref_value_db": round(value, 2),
            "target_range_db": evaluation.get("range"),
            "target_eval": evaluation.get("status"),
            "status": STATUS_OK,
        }
        self.manifest.add_take(rec)  # speichert atomar
        self.last_attempt_id = attempt
        self.evaluation = evaluation
        self.phase = REVIEW
        now = time.monotonic()
        if self._last_commit_t is not None:
            self._eta_actual += min(now - self._last_commit_t, 300.0)
            self._eta_est += estimate_slot_seconds(self.cfg, slot)
        self._last_commit_t = now
        good = evaluation.get("status") in (IN, None) and not any(r.clipped)
        release_msg = "" if slot.articulation == "release" else (" – Taste und Pedal loslassen" if slot.pedal else " – Taste loslassen")
        if good:
            self._note(f"OK ✓{release_msg}")
            if self.cfg.ui.auto_advance:
                self._review_deadline = now + self.cfg.ui.review_s
        else:
            self._note(f"Bitte prüfen{release_msg}: Leertaste = trotzdem behalten · R = wiederholen")
            self.speaker.alert(evaluation.get("spoken") or "Bitte prüfen")

    def _evaluate(self, slot: Slot, value: float, r: TakeResult) -> dict:
        ev: dict = {"value": round(value, 2)}
        if any(r.clipped):
            clipped = [m for i, m in enumerate(self.mics) if r.clipped[i]]
            ev["clipped"] = clipped
            ev["spoken"] = "Übersteuert"
        if r.stop_reason == "max_length":
            ev["note"] = "Maximallänge erreicht (nicht vollständig ausgeklungen)"
        if self.calibration is None:
            ev["status"] = None
            return ev
        status, delta, rng = self.calibration.evaluate(slot.midi, slot.play_layer, value)
        ev.update(status=status, delta=round(delta, 2), range=[round(rng[0], 2), round(rng[1], 2)])
        if status == SOFT:
            ev.setdefault("spoken", "zu leise")
        elif status == LOUD:
            ev.setdefault("spoken", "zu laut")
        return ev

    def _commit_calibration(self, slot: Slot, attempt: str, r: TakeResult, value: float) -> None:
        files = {}
        for i, m in enumerate(self.mics):
            final = Path(str(r.partial_paths[i]).replace(PARTIAL_SUFFIX, ".wav"))
            os.replace(r.partial_paths[i], final)
            files[m] = self.paths.rel(final)
        self.manifest.data["calibration_takes"].append({
            "attempt_id": attempt, "midi": slot.midi, "note": slot.note, "layer": slot.layer,
            "dynamic": slot.dynamic, "files": files, "recorded_at": now_iso(),
            "peak_dbfs": {m: round(r.peak_db[i], 2) for i, m in enumerate(self.mics)},
            "attack_rms_dbfs": {m: round(r.attack_rms_db[i], 2) for i, m in enumerate(self.mics)},
            "value_db": round(value, 2),
        })
        self.manifest.save()
        self._calib_values.append((slot.midi, slot.layer, value))
        self.evaluation = {"value": round(value, 2), "status": None}
        self.phase = REVIEW
        self._note(f"Gemessen: {value:.1f} dBFS")
        self._review_deadline = time.monotonic() + max(0.8, self.cfg.ui.review_s / 2)

    def _reject(self, rec: dict, status: str, reason: str, save: bool = True) -> None:
        moved = {}
        for m, rel in rec["files"].items():
            src = self.paths.abs(rel)
            dst = self.paths.rejected_file(src, rec["attempt_id"])
            if src.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
                moved[m] = self.paths.rel(dst)
            else:
                moved[m] = rel
        rec["status"] = status
        rec["status_reason"] = reason
        rec["status_changed"] = now_iso()
        rec["files"] = moved
        if save:
            self.manifest.save()

    # ============================================================ Anzeige
    def eta_seconds(self) -> float:
        done = self._done_ids()
        remaining = [s for s in self.main_plan if s.id not in done]
        est = sum(estimate_slot_seconds(self.cfg, s) for s in remaining)
        if self._eta_est > 0 and self._eta_actual > 0:
            est *= self._eta_actual / self._eta_est
        return est

    def slot_status(self, slot: Optional[Slot]) -> str:
        if slot is None or self.mode != "main":
            return ""
        t = self.manifest.ok_take(slot.id)
        if t is None:
            n_bad = sum(1 for x in self.manifest.takes_for(slot.id) if x["status"] == STATUS_BAD)
            return "offen" + (f" ({n_bad}× schlecht markiert)" if n_bad else "")
        ev = t.get("target_eval")
        return "aufgenommen ✓" if ev in (IN, None) else f"aufgenommen ({'zu leise' if ev == SOFT else 'zu laut'})"

    def snapshot(self) -> Snapshot:
        meters = self.recorder.meters()
        s = self.current
        nxt = self.plan[self.index + 1] if self.index + 1 < len(self.plan) else None
        target = None
        if self.calibration is not None and s is not None and self.mode == "main":
            target = self.calibration.range_for(s.midi, s.play_layer)
        done = len(self._done_ids() & {x.id for x in self.main_plan})
        return Snapshot(
            phase=self.phase, mode=self.mode, slot=s, next_slot=nxt, index=self.index,
            total=len(self.main_plan) if self.mode == "main" else len(self.plan),
            done=done if self.mode == "main" else len(self._calib_values),
            eta_s=self.eta_seconds(), message=self.message, warning=self.warning,
            evaluation=self.evaluation, target_range=target,
            meters_peak=meters.peak_db, meters_hold=meters.hold_db, meters_clip=meters.clip,
            mics=self.mics, noise_floor=self.manifest.data.get("noise_floor_dbfs") or {},
            has_calibration=self.calibration is not None, backend_name=self.backend.name,
            slot_status=self.slot_status(s),
            elapsed_s=(time.monotonic() - self._take_started) if self.phase in RECORDING_PHASES else 0.0,
        )
