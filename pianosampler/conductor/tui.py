"""Terminal-Oberfläche (textual) des Sampling-Dirigenten.

Groß und kontrastreich, damit sie aus 1–2 m Entfernung lesbar ist.
Tipp: Terminal im Vollbild, Schriftgröße ~18–24 pt.
"""
from __future__ import annotations

from functools import lru_cache

import pyfiglet
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, Label, Static

from ..plan import ART_LABEL, format_duration
from .session import (ANNOUNCING, DONE, ERROR, NOISE, PAUSED, READY, RECORDING, RELEASE_CUE, REVIEW, SETUP,
                      WAIT_ONSET, Conductor)

FONT = "ansi_regular"

PHASE_BANNER = {
    SETUP: ("START", "#000000 on #b2b2b2"),
    READY: ("BEREIT", "#000000 on #b2b2b2"),
    ANNOUNCING: ("ANSAGE", "#000000 on #b2b2b2"),
    WAIT_ONSET: ("SPIELEN", "bold #ffffff on #008700"),
    RECORDING: ("KLINGT", "bold #ffffff on #005f00"),
    RELEASE_CUE: ("LOSLASSEN", "bold #ffffff on #d70000"),
    REVIEW: ("OK", "bold #000000 on #00d700"),
    PAUSED: ("PAUSE", "bold #000000 on #d7d700"),
    NOISE: ("RUHE", "bold #ffffff on #0000d7"),
    DONE: ("FERTIG", "bold #000000 on #00d700"),
    ERROR: ("FEHLER", "bold #ffffff on #d70000"),
}

DYN_STYLE = {"ppp": "cyan", "pp": "cyan", "p": "bright_cyan", "mp": "green", "mf": "yellow", "f": "orange1",
             "ff": "red", "fff": "bold red"}


@lru_cache(maxsize=512)
def big(text: str) -> str:
    out = pyfiglet.figlet_format(text, font=FONT, width=400)
    lines = [ln.rstrip() for ln in out.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def meter_bar(db: float, hold: float, clip: bool, width: int = 46, lo: float = -60.0) -> Text:
    frac = max(0.0, min(1.0, (db - lo) / -lo))
    hfrac = max(0.0, min(1.0, (hold - lo) / -lo))
    n = int(frac * width)
    h = min(width - 1, int(hfrac * width))
    t = Text()
    for i in range(width):
        pos_db = lo + (i / width) * -lo
        color = "green" if pos_db < -12 else ("yellow" if pos_db < -3 else "red")
        if i < n:
            t.append("█", style=color)
        elif i == h and hold > lo:
            t.append("▏", style=color)
        else:
            t.append("·", style="grey35")
    t.append(f" {db:6.1f} dB", style="bold")
    if clip:
        t.append("  CLIP!", style="bold white on red")
    return t


class GotoScreen(ModalScreen[str]):
    DEFAULT_CSS = """
    GotoScreen { align: center middle; }
    #box { width: 60; height: auto; border: heavy $accent; padding: 1 2; background: $panel; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Label("Springen zu Note (z. B. C4, F#2, 60) oder Plan-Position (#123):")
            yield Input(id="goto")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def key_escape(self) -> None:
        self.dismiss("")


class ConductorApp(App):
    TITLE = "Sampling-Dirigent"
    CSS = """
    Screen { background: #101014; }
    #banner { height: 7; content-align: center middle; text-align: center; }
    #row1, #row2 { height: 8; }
    .big { width: 1fr; content-align: center middle; text-align: center; padding: 1 0 0 0; }
    #note { color: white; text-style: bold; }
    #target { height: 3; content-align: center middle; text-align: center; }
    #meters { height: auto; padding: 0 2; }
    #progress { height: 2; padding: 0 2; }
    #message { height: 2; padding: 0 2; }
    #warning { height: auto; padding: 0 2; color: red; text-style: bold; }
    #header { height: 1; background: #222230; padding: 0 1; }
    """
    BINDINGS = [
        Binding("space", "primary", "Start/Stopp/Weiter"),
        Binding("r", "repeat", "Wiederholen"),
        Binding("x", "bad", "Schlecht"),
        Binding("left,b", "back", "Zurück"),
        Binding("right,s", "skip", "Überspr."),
        Binding("g", "goto", "Springen"),
        Binding("p", "pause", "Pause"),
        Binding("escape", "abort", "Take abbrechen"),
        Binding("n", "noise", "Raumton"),
        Binding("k", "calibrate", "Kalibrieren"),
        Binding("v", "voice", "Sprache an/aus"),
        Binding("q", "quit_app", "Beenden"),
    ]

    def __init__(self, conductor: Conductor, midi_input=None):
        super().__init__()
        self.c = conductor
        self.midi_input = midi_input
        self._last_render: dict[str, object] = {}

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        yield Static(id="banner")
        with Horizontal(id="row1"):
            yield Static(classes="big", id="note")
            yield Static(classes="big", id="dyn")
        with Horizontal(id="row2"):
            yield Static(classes="big", id="pedal")
            yield Static(classes="big", id="rr")
        yield Static(id="target")
        yield Static(id="meters")
        yield Static(id="progress")
        yield Static(id="message")
        yield Static(id="warning")
        yield Footer()

    def on_mount(self) -> None:
        self.c.start()
        if self.midi_input is not None:
            self.midi_input.start()
        self.set_interval(1 / 20, self.tick)

    def _set(self, wid: str, value) -> None:
        if self._last_render.get(wid) != value:
            self._last_render[wid] = value
            self.query_one(f"#{wid}", Static).update(value)

    def tick(self) -> None:
        if self.midi_input is not None:
            for action in self.midi_input.poll():
                getattr(self, f"action_{action}")()
        c = self.c
        c.poll()
        s = c.snapshot()
        slot = s.slot
        mode = "KALIBRIERUNG" if s.mode == "calibration" else "AUFNAHME"
        self._set("header", Text.assemble(
            (f" {c.cfg.project.name} ", "bold"), " · ", (s.backend_name, "cyan"), " · ", (mode, "bold magenta"),
            " · ", ("Kalibrierung ✓" if s.has_calibration else "keine Kalibrierung", "green" if s.has_calibration else "yellow"),
            " · ", (f"Raumton ✓" if s.noise_floor else "Raumton nicht gemessen", "green" if s.noise_floor else "yellow"),
        ))
        label, style = PHASE_BANNER.get(s.phase, (s.phase.upper(), ""))
        if s.phase == REVIEW and s.evaluation:
            st = s.evaluation.get("status")
            if s.evaluation.get("clipped"):
                label, style = "CLIP", "bold #ffffff on #d70000"
            elif st == "soft":
                label, style = "ZU LEISE", "bold #000000 on #d7d700"
            elif st == "loud":
                label, style = "ZU LAUT", "bold #000000 on #d78700"
        if s.phase in (WAIT_ONSET, RECORDING, RELEASE_CUE, NOISE):
            label = f"{label} {s.elapsed_s:4.0f}s" if s.phase != WAIT_ONSET else label
        self._set("banner", Text(big(label), justify="center"))
        if self._last_render.get("banner_style") != style:
            self._last_render["banner_style"] = style
            parts = style.replace("bold", "").split(" on ")
            w = self.query_one("#banner", Static)
            w.styles.color = parts[0].strip() or "white"
            w.styles.background = parts[1].strip() if len(parts) > 1 else "transparent"
        if slot is not None:
            self._set("note", Text.assemble((big(slot.note), "bold white"), "\n", (f"MIDI {slot.midi}", "grey70")))
            dyn_style = DYN_STYLE.get(slot.dynamic, "white")
            if slot.articulation == "release":
                sub = f"Release {slot.layer}/{slot.layers_total} – anschlagen in {slot.dynamic}, auf Signal loslassen"
            else:
                sub = f"Layer {slot.layer}/{slot.layers_total} · Velocity {slot.vel_lo}–{slot.vel_hi}" if slot.vel_hi else f"Layer {slot.layer}/{slot.layers_total}"
            self._set("dyn", Text.assemble((big(f"{slot.dynamic} {slot.play_layer}/{c.cfg.dynamics.layers}"), f"bold {dyn_style}"), "\n", (sub, "grey70")))
            if slot.articulation == "pedOn":
                ped, pst = "PEDAL", "bold black on yellow"
            elif slot.articulation == "release":
                ped, pst = "RELEASE", "bold white on purple"
            elif slot.articulation == "calib":
                ped, pst = "KALIB", "bold white on blue"
            else:
                ped, pst = "OHNE PED", "bold grey85"
            self._set("pedal", Text.assemble((big(ped), pst), "\n", (ART_LABEL.get(slot.articulation, ""), "grey70")))
            self._set("rr", Text.assemble((big(f"RR {slot.rr}/{slot.rr_total}"), "bold white"), "\n", (s.slot_status, "grey70")))
        # Zielbereich + Messwert
        t = Text(justify="center")
        if s.target_range:
            lo, hi = s.target_range
            t.append(f"Ziel ({c.cfg.calibration.metric}): {lo:.1f} … {hi:.1f} dBFS", style="bold")
        elif s.mode == "main":
            t.append("Keine Kalibrierung – K drücken, um Zielbereiche zu erstellen", style="yellow")
        if s.evaluation and s.evaluation.get("value") is not None:
            ev = s.evaluation
            st = ev.get("status")
            mark = {"in": ("  ✓ im Ziel", "bold green"), "soft": (f"  ▼ {ev.get('delta', 0):+.1f} dB zu leise", "bold yellow"),
                    "loud": (f"  ▲ {ev.get('delta', 0):+.1f} dB zu laut", "bold orange1")}.get(st, ("", ""))
            t.append(f"   gemessen: {ev['value']:.1f} dBFS", style="bold white")
            t.append(*mark)
            if ev.get("clipped"):
                t.append(f"   CLIPPING: {', '.join(ev['clipped'])}", style="bold white on red")
            if ev.get("note"):
                t.append(f"\n{ev['note']}", style="yellow")
        self._set("target", t)
        # Meter
        m = Text()
        width = max(10, min(60, self.size.width - 40))
        for i, mic in enumerate(s.mics):
            nf = s.noise_floor.get(mic)
            m.append(f"{mic:>10} ", style="bold")
            m.append_text(meter_bar(s.meters_peak[i], s.meters_hold[i], s.meters_clip[i], width))
            if nf is not None:
                m.append(f"   Rauschen {nf:.0f}", style="grey50")
            m.append("\n")
        self._set("meters", m)
        # Fortschritt
        frac = s.done / s.total if s.total else 0
        bw = max(10, self.size.width - 70)
        p = Text()
        p.append("█" * int(frac * bw), style="green")
        p.append("░" * (bw - int(frac * bw)), style="grey35")
        p.append(f"  {s.done}/{s.total} ({frac * 100:.0f} %)", style="bold")
        if s.mode == "main":
            p.append(f" · Rest ~{format_duration(s.eta_s)}", style="bold cyan")
            p.append(f" · Position #{s.index + 1}")
        if s.next_slot:
            n = s.next_slot
            p.append(f"\nAls Nächstes: {n.note} {n.dynamic} {ART_LABEL.get(n.articulation, '')} rr{n.rr}", style="grey70")
        self._set("progress", p)
        self._set("message", Text(s.message, style="bold white"))
        self._set("warning", Text(s.warning, style="bold red") if s.warning else Text(""))

    # ------------------------------------------------------------ Aktionen
    def action_primary(self) -> None:
        self.c.primary()

    def action_repeat(self) -> None:
        self.c.repeat()

    def action_bad(self) -> None:
        self.c.mark_bad()

    def action_back(self) -> None:
        self.c.back()

    def action_skip(self) -> None:
        self.c.skip()

    def action_pause(self) -> None:
        self.c.pause()

    def action_abort(self) -> None:
        if self.c.mode == "calibration" and not self.c.recorder.busy:
            self.c.cancel_calibration()
        else:
            self.c.abort()

    def action_noise(self) -> None:
        self.c.measure_noise(5.0)

    def action_calibrate(self) -> None:
        self.c.start_calibration()

    def action_voice(self) -> None:
        sp = self.c.speaker
        sp.enabled = (not sp.enabled) and sp.exe is not None
        self.c._note(f"Sprachausgabe {'an' if sp.enabled else 'aus'}")

    def action_goto(self) -> None:
        def done(value: str | None) -> None:
            if value:
                self.c.goto(value)
        self.push_screen(GotoScreen(), done)

    def action_quit_app(self) -> None:
        self.exit()

    def on_unmount(self) -> None:
        try:
            if self.midi_input is not None:
                self.midi_input.stop()
        finally:
            self.c.shutdown()
