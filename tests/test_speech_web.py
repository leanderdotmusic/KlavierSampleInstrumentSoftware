import json
import threading
import time
import urllib.request

from pianosampler.conductor import web
from pianosampler.conductor.headless import make_dry_backend
from pianosampler.conductor.session import Conductor
from pianosampler.plan import build_plan
from pianosampler.speech import Speaker, announcement


def slots(small_cfg):
    return build_plan(small_cfg())


def test_announcement_minimal_only_changes(small_cfg):
    p = slots(small_cfg)
    # p[0]: C4 pedOff L1 rr1, p[1]: rr2, p[2]: L2, p[6]: pedOn
    assert announcement(p[0], None, "minimal") == "C 4"
    assert announcement(p[1], p[0], "minimal") == ""
    assert announcement(p[2], p[1], "minimal") == ""
    assert announcement(p[6], p[5], "minimal") == "mit Pedal"


def test_announcement_normal_and_full(small_cfg):
    p = slots(small_cfg)
    assert announcement(p[0], None, "normal") == "C 4, ohne Pedal, piano"
    assert announcement(p[1], p[0], "normal") == ""
    assert announcement(p[2], p[1], "normal") == "mezzoforte"
    assert announcement(p[1], p[0], "full") == "piano, 2 von 2" or announcement(p[1], p[0], "full").endswith("2 von 2")
    assert announcement(p[0], None, "off") == ""
    assert announcement(p[0], None, "chime") == ""


def test_speaker_off_is_silent():
    sp = Speaker(enabled=True, mode="off")
    assert not sp.enabled
    sp.say("x")
    assert not sp.busy


def test_build_state_is_json(small_cfg):
    cfg = small_cfg()
    c = Conductor(cfg, make_dry_backend(cfg), threaded=False, speaker=Speaker(enabled=False))
    c.start()
    st = web.build_state(c)
    json.dumps(st)
    assert st["slot"]["note"] == "C4" and st["total"] == len(build_plan(cfg))
    assert st["banner"]["kind"] == "idle"
    assert len(st["meters"]) == 3
    assert web.pretty_note("C#3") == "C♯3"
    c.shutdown()


def test_apply_command_voice_cycles(small_cfg):
    cfg = small_cfg()
    c = Conductor(cfg, make_dry_backend(cfg), threaded=False, speaker=Speaker(enabled=False, mode="off"))
    c.start()
    web.apply_command(c, "voice", "")
    assert c.speaker.mode == "chime"
    assert web.apply_command(c, "quit", "") is False
    c.shutdown()


def test_http_server_roundtrip(small_cfg):
    cfg = small_cfg()
    c = Conductor(cfg, make_dry_backend(cfg, realtime=True, speed=4), threaded=True, speaker=Speaker(enabled=False))
    port = web._free_port("127.0.0.1", 18765)
    t = threading.Thread(target=web.run_web, args=(c,), kwargs=dict(port=port, open_browser=False, max_seconds=4))
    t.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            html = urllib.request.urlopen(base + "/", timeout=1).read().decode()
            break
        except OSError:
            time.sleep(0.1)
    assert "Sampling-Dirigent" in html
    st = json.loads(urllib.request.urlopen(base + "/api/state", timeout=1).read())
    assert st["alive"] and st["phase"] in ("setup", "ready")
    req = urllib.request.Request(base + "/api/cmd", data=json.dumps({"cmd": "skip"}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    assert json.loads(urllib.request.urlopen(req, timeout=1).read())["ok"]
    bad = urllib.request.Request(base + "/api/cmd", data=json.dumps({"cmd": "rm -rf"}).encode(), method="POST")
    try:
        urllib.request.urlopen(bad, timeout=1)
        assert False
    except urllib.error.HTTPError as e:
        assert e.code == 400
    time.sleep(0.3)
    st = json.loads(urllib.request.urlopen(base + "/api/state", timeout=1).read())
    assert st["position"] == 2
    t.join(timeout=10)
    assert not t.is_alive()


def test_chime_when_nothing_to_say(small_cfg, monkeypatch):
    p = slots(small_cfg)
    sp = Speaker(enabled=True, mode="normal")
    sp.enabled = True  # auch ohne macOS testen
    said = []
    monkeypatch.setattr(sp, "say", lambda t: said.append(t))
    monkeypatch.setattr(sp, "chime", lambda: said.append("<chime>"))
    sp.announce(p[0], None)
    sp.announce(p[1], p[0])  # gleiche Dynamik, nächste Runde
    sp.announce(p[2], p[1])  # neue Dynamik
    assert said == ["C 4, ohne Pedal, piano", "<chime>", "mezzoforte"]
    sp.chime_when_silent = False
    said.clear()
    sp.announce(p[1], p[0])
    assert said == []
