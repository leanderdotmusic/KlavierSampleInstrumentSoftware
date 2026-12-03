"""Einrichtungs-Assistent: Projekt im Browser konfigurieren, als YAML speichern.

`pianosampler setup projekt.yaml` öffnet ein Formular mit allen wichtigen
Parametern und einer Live-Vorschau (Takes, Dauer, Speicher). Nach dem
Speichern kann direkt der Dirigent (Dry-Run oder Aufnahme) gestartet werden –
auf demselben Port, die Seite lädt sich dann einfach neu.
"""
from __future__ import annotations

import json
import os
import queue
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from pydantic import ValidationError

from .config import Config, dump_config
from .manifest import Manifest
from .naming import SessionPaths
from .notes import DEFAULT_DYNAMICS, midi_to_note
from .plan import plan_stats
from .speech import list_voices

STATIC = Path(__file__).resolve().parent / "conductor" / "static"
EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "example.yaml"
ACTIONS = ("save", "dry_run", "record")

HEADER = """# Projektkonfiguration – erstellt/bearbeitet mit `pianosampler setup`.
# Kann auch von Hand bearbeitet werden; alle Optionen mit Erklärung: config/example.yaml
"""


def initial_config(path: Path) -> Tuple[Dict[str, Any], bool]:
    """(config-dict, existiert_bereits). Neue Projekte starten mit den Werten aus example.yaml."""
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Config.model_validate(data).model_dump(mode="json"), True
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8")) if EXAMPLE.exists() else {}
    cfg = Config.model_validate(data or {})
    d = cfg.model_dump(mode="json")
    stem = path.stem.strip()
    if stem:
        try:
            d["project"]["name"] = Config.model_validate({"project": {"name": stem}}).project.name
        except ValidationError:
            pass
    return d, False


def session_info(cfg: Config) -> Dict[str, Any]:
    """Gibt es zu diesem Projekt schon Aufnahmen? Passt die Konfiguration dazu?"""
    paths = SessionPaths.for_config(cfg)
    info: Dict[str, Any] = {"dir": str(paths.root), "exists": False}
    if paths.manifest.exists():
        try:
            m = Manifest.load(paths.manifest)
        except Exception as e:  # defektes Manifest: nur anzeigen
            info.update(exists=True, error=str(e))
            return info
        info.update(
            exists=True,
            takes_ok=len(m.done_slot_ids()),
            compatible=m.data.get("config_fingerprint") == cfg.fingerprint(),
            has_calibration=bool(m.data.get("calibration")),
        )
    return info


def format_errors(e: ValidationError) -> List[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "__root__")
        msg = str(err.get("msg", "")).replace("Value error, ", "")
        out.append(f"{loc}: {msg}" if loc and loc not in msg else msg)
    return out


def validate(data: Dict[str, Any]) -> Tuple[Optional[Config], List[str]]:
    try:
        return Config.model_validate(data), []
    except ValidationError as e:
        return None, format_errors(e)
    except (ValueError, TypeError) as e:
        return None, [str(e)]


def preview(data: Dict[str, Any]) -> Dict[str, Any]:
    cfg, errors = validate(data)
    if cfg is None:
        return {"ok": False, "errors": errors}
    try:
        stats = plan_stats(cfg)
    except (ValueError, AssertionError) as e:
        return {"ok": False, "errors": [str(e)]}
    sess = session_info(cfg)
    warnings = []
    if sess.get("exists") and sess.get("compatible") is False:
        warnings.append(
            f"Im Ordner {sess['dir']} gibt es schon {sess.get('takes_ok', 0)} Aufnahmen mit anderer Grund-"
            "Einstellung (Projektname, Samplerate, Mikrofone, Layeranzahl oder Dateischema). "
            "Bitte einen neuen Projektnamen wählen oder diese Werte zurückstellen."
        )
    elif sess.get("exists"):
        warnings.append(f"Bestehende Session mit {sess.get('takes_ok', 0)} fertigen Takes – sie wird fortgesetzt.")
    if stats["takes"] == 0:
        warnings.append("Der Plan ist leer – mindestens eine Artikulation aktivieren.")
    return {"ok": True, "stats": stats, "session": sess, "warnings": warnings}


def write_config(path: Path, cfg: Config) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(HEADER + "\n" + dump_config(cfg))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def save(path: Path, data: Dict[str, Any]) -> Dict[str, Any]:
    cfg, errors = validate(data)
    if cfg is None:
        return {"ok": False, "errors": errors}
    sess = session_info(cfg)
    if sess.get("exists") and sess.get("compatible") is False:
        return {"ok": False, "errors": [
            "Diese Einstellungen passen nicht zu den vorhandenen Aufnahmen im Projektordner. "
            "Neuen Projektnamen wählen oder Projektname/Samplerate/Mikrofone/Layeranzahl zurückstellen."]}
    write_config(path, cfg)
    return {"ok": True, "path": str(path)}


def meta() -> Dict[str, Any]:
    voices = [n for n, lang in list_voices() if lang.startswith("de_")]
    return {
        "voices": voices,
        "dynamics_defaults": {str(k): v for k, v in DEFAULT_DYNAMICS.items()},
        "keys": [midi_to_note(m) for m in range(21, 109)],
    }


def _handler(path: Path, actions: "queue.Queue[Tuple[str, Config]]"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def _send(self, code: int, obj: Any, ctype: str = "application/json; charset=utf-8") -> None:
            body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(200, (STATIC / "setup.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path.startswith("/api/config"):
                try:
                    data, exists = initial_config(path)
                except (ValidationError, ValueError, yaml.YAMLError) as e:
                    self._send(200, {"error": f"Konfiguration {path} ist fehlerhaft: {e}"})
                    return
                self._send(200, {"path": str(path.resolve()), "exists": exists, "config": data, **meta()})
            elif self.path.startswith("/api/state"):
                # Der Dirigent läuft noch nicht – die Setup-Seite fragt hier nach, ob sie neu laden soll
                self._send(200, {"alive": False, "setup": True})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 1_000_000)
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                self._send(400, {"ok": False, "errors": ["Ungültige Anfrage"]})
                return
            data = body.get("config")
            if not isinstance(data, dict):
                self._send(400, {"ok": False, "errors": ["config fehlt"]})
                return
            if self.path == "/api/preview":
                self._send(200, preview(data))
            elif self.path == "/api/save":
                action = body.get("action", "save")
                if action not in ACTIONS:
                    self._send(400, {"ok": False, "errors": ["Unbekannte Aktion"]})
                    return
                res = save(path, data)
                if res["ok"] and action != "save":
                    cfg, _ = validate(data)
                    if action == "record" and cfg.audio.mode != "dry_run":
                        res = {"ok": False, "errors": [
                            "Echte Aufnahme über den F8n kommt mit Schritt 3. Gespeichert ist die Konfiguration "
                            "aber – zum Ausprobieren 'Dry-Run starten'."]}
                    else:
                        actions.put((action, cfg))
                        res["starting"] = True
                self._send(200, res)
            else:
                self._send(404, {"ok": False})

    return Handler


def run_setup(path: Path, host: str = "127.0.0.1", port: int = 8765,
              open_browser: bool = True) -> Optional[Tuple[str, Config, int]]:
    """Startet den Assistenten. Rückgabe (aktion, config, port), wenn der Dirigent starten soll."""
    from .conductor.web import _free_port

    path = Path(path)
    actions: "queue.Queue[Tuple[str, Config]]" = queue.Queue()
    port = _free_port(host, port)
    server = ThreadingHTTPServer((host, port), _handler(path, actions))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="setup-web", daemon=True).start()
    url = f"http://localhost:{port}/"
    print(f"\nEinrichtungs-Assistent: {url}")
    print(f"Konfigurationsdatei: {path.resolve()}")
    print("Beenden mit Strg+C (gespeichert wird nur über den Button im Browser).\n")
    if open_browser:
        webbrowser.open(url)
    try:
        while True:
            try:
                action, cfg = actions.get(timeout=0.2)
                break
            except queue.Empty:
                continue
    except KeyboardInterrupt:
        return None
    finally:
        server.shutdown()
        server.server_close()
    return action, cfg, port
