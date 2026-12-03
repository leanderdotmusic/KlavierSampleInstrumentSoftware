"""Kommandozeile: `pianosampler <befehl> ...` bzw. `python -m pianosampler ...`."""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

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

    try:
        c = Conductor(cfg, backend, threaded=True, force=args.force)
    except SessionError as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 2
    from .conductor.tui import ConductorApp

    ConductorApp(c).run()
    print(f"Session gespeichert: {c.paths.root}")
    for line in c.log[-10:]:
        print("  " + line)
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
    sr.set_defaults(func=cmd_record)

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
