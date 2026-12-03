"""Kommandozeile: `pianosampler <befehl> ...` bzw. `python -m pianosampler ...`."""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Optional

from .config import load_config
from .plan import ART_LABEL, build_plan, estimate_slot_seconds, format_duration, plan_summary

EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "example.yaml"


def cmd_plan(args) -> int:
    cfg = load_config(args.config)
    slots = build_plan(cfg)
    print(plan_summary(cfg, slots))
    if args.list:
        print()
        t = 0.0
        for i, s in enumerate(slots, 1):
            t += estimate_slot_seconds(cfg, s)
            print(f"#{i:<5} {s.note:<4} n{s.midi:03d} {s.dynamic:<4} L{s.layer}/{s.layers_total} "
                  f"vel {s.vel_lo:>3}-{s.vel_hi:<3} rr{s.rr}/{s.rr_total} {ART_LABEL[s.articulation]:<11} "
                  f"max {s.max_length_s:5.1f}s  ~{format_duration(t)}")
    return 0


def cmd_record(args) -> int:
    cfg = load_config(args.config)
    if args.dry_run:
        cfg.audio.mode = "dry_run"
    if args.output:
        cfg.project.output_dir = args.output
    from .conductor.session import Conductor, SessionError

    if cfg.audio.mode == "dry_run":
        from .conductor.headless import make_dry_backend, run_headless

        if args.auto:
            from .speech import Speaker

            backend = make_dry_backend(cfg, seed=args.seed, realtime=False)
            try:
                c = Conductor(cfg, backend, threaded=False, speaker=Speaker(enabled=False), force=args.force)
            except SessionError as e:
                print(f"Fehler: {e}", file=sys.stderr)
                return 2

            def progress(c):
                s = c.snapshot()
                t = c.manifest.find(c.last_attempt_id)
                print(f"[{s.done:>5}/{s.total}] {t['note']:<4} {t['dynamic']:<4} rr{t['rr']} {t['articulation']:<8} "
                      f"{t['ref_value_db']:6.1f} dBFS  {t['target_eval'] or '-':<5} {t['stop_reason']}")

            c = run_headless(cfg, max_takes=args.max_takes, on_take=progress, conductor=c)
            c.shutdown()
            print(f"\nFertig. Session: {c.paths.root}")
            return 0
        backend = make_dry_backend(cfg, seed=args.seed, realtime=True, speed=args.speed)
    elif cfg.audio.mode == "usb":
        print("Echte Aufnahme über USB folgt in Schritt 3. Bis dahin: --dry-run", file=sys.stderr)
        return 2
    else:
        print("SD-Modus folgt in Schritt 3.", file=sys.stderr)
        return 2

    return run_conductor(cfg, backend, args)


def run_conductor(cfg, backend, args, open_browser: Optional[bool] = None) -> int:
    from .conductor.session import Conductor, SessionError

    try:
        c = Conductor(cfg, backend, threaded=True, force=getattr(args, "force", False))
    except SessionError as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2
    if getattr(args, "ui", "web") == "terminal":
        from .conductor.tui import ConductorApp

        ConductorApp(c).run()
    else:
        from .conductor.web import run_web

        if open_browser is None:
            open_browser = not args.no_browser
        run_web(c, host=args.host, port=args.port, open_browser=open_browser)
    print(f"Session gespeichert: {c.paths.root}")
    for line in c.log[-10:]:
        print("  " + line)
    return 0


def cmd_setup(args) -> int:
    from .setup_wizard import run_setup

    result = run_setup(Path(args.path), host=args.host, port=args.port, open_browser=not args.no_browser)
    if result is None:
        print("Assistent beendet.")
        return 0
    action, cfg, port = result
    print(f"Konfiguration gespeichert: {Path(args.path).resolve()}")
    if action == "dry_run":
        cfg.audio.mode = "dry_run"
    if cfg.audio.mode != "dry_run":
        print("Echte Aufnahme folgt in Schritt 3.", file=sys.stderr)
        return 2
    from .conductor.headless import make_dry_backend

    backend = make_dry_backend(cfg, seed=None, realtime=True, speed=args.speed)
    args.port = port  # gleicher Port -> die Seite im Browser lädt einfach neu
    args.ui = "web"
    return run_conductor(cfg, backend, args, open_browser=False)


def cmd_voices(args) -> int:
    from .speech import Speaker, list_voices

    voices = list_voices()
    if not voices:
        print("Keine Stimmen gefunden (nur unter macOS verfügbar).")
        return 1
    shown = [v for v in voices if args.all or v[1].startswith("de_")]
    for name, lang in shown:
        tag = "  <- empfohlen" if "Premium" in name or "Enhanced" in name or "Erweitert" in name else ""
        print(f"  {name:<28} {lang}{tag}")
    if not any("Premium" in n or "Enhanced" in n for n, _ in shown):
        print("\nTipp: Natürlicher klingende Stimmen gibt es kostenlos unter Systemeinstellungen > Bedienungshilfen >")
        print("Gesprochene Inhalte > Systemstimme > Stimmen verwalten > Deutsch (z. B. Anna oder Petra 'Premium').")
    if args.try_voice:
        sp = Speaker(True, args.try_voice, 170, "full", 0.6)
        sp.say("Cis 3, mit Pedal, mezzopiano")
        while sp.busy:
            import time
            time.sleep(0.1)
    return 0


def cmd_init(args) -> int:
    dst = Path(args.path)
    if dst.exists() and not args.overwrite:
        print(f"{dst} existiert bereits (--overwrite zum Überschreiben)", file=sys.stderr)
        return 1
    shutil.copy(EXAMPLE, dst)
    print(f"Vorlage geschrieben: {dst}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pianosampler", description="Sampling-Dirigent und Processor für Klavier-Samples")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("plan", help="Aufnahmeplan anzeigen (Anzahl, Zeit, Speicher)")
    sp.add_argument("config")
    sp.add_argument("--list", action="store_true", help="alle Takes auflisten")
    sp.set_defaults(func=cmd_plan)

    sr = sub.add_parser("record", help="Sampling-Dirigent starten")
    sr.add_argument("config")
    sr.add_argument("--dry-run", action="store_true", help="ohne Hardware, simulierte Takes")
    sr.add_argument("--auto", action="store_true", help="nur Dry-Run: kompletter Durchlauf ohne UI")
    sr.add_argument("--max-takes", type=int, default=None, help="mit --auto: nach n Takes stoppen")
    sr.add_argument("--speed", type=float, default=3.0, help="Dry-Run-UI: Zeitraffer-Faktor (Standard 3)")
    sr.add_argument("--seed", type=int, default=None)
    sr.add_argument("--output", help="Ausgabeordner überschreiben")
    sr.add_argument("--force", action="store_true", help="Session trotz geänderter Konfiguration fortsetzen")
    sr.add_argument("--ui", choices=["web", "terminal"], default="web",
                    help="Oberfläche: web (Browser, Standard) oder terminal")
    sr.add_argument("--host", default="127.0.0.1",
                    help="Web-UI: 0.0.0.0 = auch für iPad/andere Geräte im Netz erreichbar")
    sr.add_argument("--port", type=int, default=8765)
    sr.add_argument("--no-browser", action="store_true", help="Browser nicht automatisch öffnen")
    sr.set_defaults(func=cmd_record)

    sv = sub.add_parser("voices", help="installierte deutsche Stimmen anzeigen / Probe hören")
    sv.add_argument("--all", action="store_true", help="alle Sprachen")
    sv.add_argument("--try", dest="try_voice", metavar="STIMME", help="Probe-Ansage mit dieser Stimme abspielen")
    sv.set_defaults(func=cmd_voices)

    su = sub.add_parser("setup", help="Projekt im Browser einrichten (Formular mit Live-Vorschau)")
    su.add_argument("path", nargs="?", default="projekt.yaml", help="Konfigurationsdatei (neu oder bestehend)")
    su.add_argument("--host", default="127.0.0.1")
    su.add_argument("--port", type=int, default=8765)
    su.add_argument("--no-browser", action="store_true")
    su.add_argument("--speed", type=float, default=3.0, help="Dry-Run: Zeitraffer-Faktor")
    su.set_defaults(func=cmd_setup)

    si = sub.add_parser("init-config", help="kommentierte Beispielkonfiguration anlegen")
    si.add_argument("path", nargs="?", default="session.yaml")
    si.add_argument("--overwrite", action="store_true")
    si.set_defaults(func=cmd_init)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError) as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
