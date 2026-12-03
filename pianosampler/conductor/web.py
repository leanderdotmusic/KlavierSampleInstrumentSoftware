"""Lokale Web-Oberfläche des Sampling-Dirigenten.

Ein kleiner HTTP-Server (nur Standardbibliothek) liefert eine Seite, die den
Zustand 10× pro Sekunde abfragt und Tastendrücke als Befehle zurückschickt.
Die Ablaufsteuerung (Conductor) läuft ausschließlich im Haupt-Thread; die
HTTP-Threads legen Befehle nur in eine Queue und lesen den letzten Zustand.

Standardmäßig nur auf diesem Rechner erreichbar (127.0.0.1). Mit
--host 0.0.0.0 kann z. B. ein iPad im selben WLAN die Anzeige öffnen.
"""
from __future__ import annotations

import json
import queue
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from ..plan import ART_LABEL, format_duration
from ..speech import MODES
from .session import (ANNOUNCING, DONE, ERROR, NOISE, PAUSED, READY, RECORDING, RELEASE_CUE, REVIEW, SETUP,
                      WAIT_ONSET, Conductor)

STATIC = Path(__file__).resolve().parent / "static"

ALLOWED = {"primary", "repeat", "bad", "back", "skip", "goto", "pause", "abort", "noise", "calibrate", "voice", "quit"}

BANNER = {
    SETUP: ("Bereit – Leertaste zum Start", "idle"),
    READY: ("Bereit – Leertaste zum Start", "idle"),
    ANNOUNCING: ("Ansage …", "idle"),
    WAIT_ONSET: ("Jetzt spielen", "play"),
    RECORDING: ("Klingt aus", "sustain"),
    RELEASE_CUE: ("Jetzt loslassen", "release"),
    REVIEW: ("✓ OK", "ok"),
    PAUSED: ("Pause", "pause"),
    NOISE: ("Ruhe bitte – Raumton", "noise"),
    DONE: ("Fertig!", "ok"),
    ERROR: ("Fehler", "error"),
}


def pretty_note(note: str) -> str:
    return note.replace("#", "♯")


def build_state(c: Conductor) -> Dict[str, Any]:
    s = c.snapshot()
    slot = s.slot
    text, kind = BANNER.get(s.phase, (s.phase, "idle"))
    ev = s.evaluation or None
    if s.phase == REVIEW and ev:
        if ev.get("clipped"):
            text, kind = "Übersteuert!", "error"
        elif ev.get("status") == "soft":
            text, kind = "Zu leise", "warn"
        elif ev.get("status") == "loud":
            text, kind = "Zu laut", "warn"
        elif s.mode == "calibration":
            text = "Gemessen"
    if s.phase in (RECORDING, RELEASE_CUE, NOISE):
        text = f"{text} · {s.elapsed_s:.0f} s"
    if s.mode == "calibration" and s.phase in (SETUP, READY):
        text = "Kalibrierung – Leertaste zum Start"

    slot_d = None
    if slot is not None:
        slot_d = {
            "note": pretty_note(slot.note),
            "midi": slot.midi,
            "dynamic": slot.dynamic,
            "play_layer": slot.play_layer,
            "layers": c.cfg.dynamics.layers,
            "layer": slot.layer,
            "layers_total": slot.layers_total,
            "vel_lo": slot.vel_lo,
            "vel_hi": slot.vel_hi,
            "rr": slot.rr,
            "rr_total": slot.rr_total,
            "articulation": slot.articulation,
            "art_label": ART_LABEL.get(slot.articulation, "Kalibrierung"),
            "hold_s": slot.hold_s,
        }
    nxt = None
    if s.next_slot is not None:
        n = s.next_slot
        nxt = f"{pretty_note(n.note)} {n.dynamic} · {ART_LABEL.get(n.articulation, 'Kalibrierung')} · Runde {n.rr}"
    meters = []
    for i, mic in enumerate(s.mics):
        meters.append({"mic": mic, "peak": round(s.meters_peak[i], 1), "hold": round(s.meters_hold[i], 1),
                       "clip": s.meters_clip[i], "noise": s.noise_floor.get(mic)})
    return {
        "alive": True,
        "project": c.cfg.project.name,
        "backend": s.backend_name,
        "mode": s.mode,
        "phase": s.phase,
        "banner": {"text": text, "kind": kind},
        "slot": slot_d,
        "slot_status": s.slot_status,
        "next": nxt,
        "done": s.done,
        "total": s.total,
        "position": s.index + 1,
        "eta": format_duration(s.eta_s) if s.mode == "main" else "",
        "target": list(s.target_range) if s.target_range else None,
        "metric": c.cfg.calibration.metric,
        "evaluation": ev,
        "meters": meters,
        "message": s.message,
        "warning": s.warning,
        "has_calibration": s.has_calibration,
        "noise_measured": bool(s.noise_floor),
        "speech_mode": c.speaker.mode if c.speaker.enabled else "off",
        "time": time.time(),
    }


class _State:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._json = b'{"alive": false}'

    def set(self, d: Dict[str, Any]) -> None:
        data = json.dumps(d, ensure_ascii=False).encode("utf-8")
        with self._lock:
            self._json = data

    def get(self) -> bytes:
        with self._lock:
            return self._json


def _make_handler(state: _State, commands: "queue.Queue[tuple]"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # kein Log-Spam im Terminal
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path.startswith("/api/state"):
                self._send(200, state.get(), "application/json; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if self.path != "/api/cmd":
                self._send(404, b"not found", "text/plain")
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 10_000)
                body = json.loads(self.rfile.read(length) or b"{}")
                cmd = str(body.get("cmd", ""))
                arg = str(body.get("arg", ""))[:40]
            except (ValueError, json.JSONDecodeError):
                self._send(400, b'{"ok": false}', "application/json")
                return
            if cmd not in ALLOWED:
                self._send(400, b'{"ok": false}', "application/json")
                return
            commands.put((cmd, arg))
            self._send(200, b'{"ok": true}', "application/json")

    return Handler


def apply_command(c: Conductor, cmd: str, arg: str) -> bool:
    """Führt einen Befehl aus. Rückgabe False = beenden."""
    if cmd == "quit":
        return False
    if cmd == "primary":
        c.primary()
    elif cmd == "repeat":
        c.repeat()
    elif cmd == "bad":
        c.mark_bad()
    elif cmd == "back":
        c.back()
    elif cmd == "skip":
        c.skip()
    elif cmd == "goto" and arg:
        c.goto(arg)
    elif cmd == "pause":
        c.pause()
    elif cmd == "abort":
        if c.mode == "calibration" and not c.recorder.busy:
            c.cancel_calibration()
        else:
            c.abort()
    elif cmd == "noise":
        c.measure_noise(5.0)
    elif cmd == "calibrate":
        c.start_calibration()
    elif cmd == "voice":
        sp = c.speaker
        cur = sp.mode if sp.enabled else "off"
        new = MODES[(MODES.index(cur) + 1) % len(MODES)]
        sp.mode = new
        sp.enabled = new != "off"
        sp.stop()
        c._note(f"Sprachausgabe: {new}")
    return True


def _free_port(host: str, port: int) -> int:
    for p in range(port, port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    raise OSError(f"Kein freier Port ab {port}")


def run_web(c: Conductor, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True,
            max_seconds: Optional[float] = None) -> None:
    state = _State()
    commands: "queue.Queue[tuple]" = queue.Queue()
    port = _free_port(host, port)
    server = ThreadingHTTPServer((host, port), _make_handler(state, commands))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()

    c.start()
    state.set(build_state(c))
    shown_host = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    url = f"http://{shown_host}:{port}/"
    print(f"\nSampling-Dirigent läuft: {url}")
    if host == "0.0.0.0":
        print(f"Von iPad/anderem Gerät im selben Netz: http://{socket.gethostname()}:{port}/")
    print("Im Browser: F = Vollbild. Beenden mit Q im Browser oder Strg+C hier.\n")
    if open_browser:
        webbrowser.open(url)

    started = time.monotonic()
    running = True
    try:
        while running:
            while True:
                try:
                    cmd, arg = commands.get_nowait()
                except queue.Empty:
                    break
                running = apply_command(c, cmd, arg)
                if not running:
                    break
            c.poll()
            state.set(build_state(c))
            if max_seconds is not None and time.monotonic() - started > max_seconds:
                break
            time.sleep(0.03)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            c.shutdown()
        finally:
            d = {"alive": False, "ended": True}
            state.set(d)
            time.sleep(0.4)  # der Seite Zeit geben, "beendet" anzuzeigen
            server.shutdown()
            server.server_close()
