import json
import threading
import time
import urllib.request

import yaml

from pianosampler import setup_wizard as W
from pianosampler.config import Config, load_config


def test_new_project_uses_example_defaults(tmp_path):
    data, exists = W.initial_config(tmp_path / "mein flügel.yaml")
    assert not exists
    assert data["project"]["name"] == "mein-fluegel"
    assert data["dynamics"]["layers"] == 8 and len(data["audio"]["channels"]) == 6


def test_preview_reflects_changes(tmp_path):
    data, _ = W.initial_config(tmp_path / "p.yaml")
    data["project"]["output_dir"] = str(tmp_path)
    full = W.preview(data)
    assert full["ok"] and full["stats"]["takes"] == 1290
    data["dynamics"]["layers"] = 4
    data["dynamics"]["names"] = None  # Standardnamen
    data["articulations"]["release"]["play_layers"] = [1, 3]
    data["notes"]["step"] = "major_third"
    small = W.preview(data)
    assert small["ok"] and small["stats"]["takes"] < full["stats"]["takes"]
    assert small["stats"]["dynamics"] == ["pp", "mp", "mf", "ff"]
    assert "mit Pedal" in small["stats"]["takes_by_articulation"]


def test_preview_reports_errors(tmp_path):
    data, _ = W.initial_config(tmp_path / "p.yaml")
    data["notes"]["start"], data["notes"]["end"] = "C5", "C4"
    res = W.preview(data)
    assert not res["ok"] and any("unter" in e for e in res["errors"])


def test_save_writes_loadable_yaml(tmp_path):
    path = tmp_path / "cfg" / "p.yaml"
    data, _ = W.initial_config(path)
    data["project"]["output_dir"] = str(tmp_path)
    data["dynamics"]["layers"] = 6
    data["dynamics"]["names"] = ["pp", "p", "mp", "mf", "f", "ff"]
    data["articulations"]["release"]["play_layers"] = [7]
    assert not W.save(path, data)["ok"]  # Stufe 7 gibt es bei 6 Stufen nicht
    data["articulations"]["release"]["play_layers"] = [2, 4, 6]
    assert W.save(path, data)["ok"]
    text = path.read_text()
    assert text.startswith("# Projektkonfiguration")
    cfg = load_config(path)
    assert cfg.dynamics.layers == 6
    again, exists = W.initial_config(path)
    assert exists and again["dynamics"]["layers"] == 6


def test_save_refuses_incompatible_existing_session(tmp_path, small_cfg):
    from pianosampler.conductor.headless import run_headless

    cfg = small_cfg()
    c = run_headless(cfg, max_takes=1)
    c.shutdown()
    data = cfg.model_dump(mode="json")
    assert W.preview(data)["session"]["takes_ok"] == 1
    data["dynamics"]["layers"] = 5
    data["dynamics"]["names"] = None
    res = W.save(tmp_path / "x.yaml", data)
    assert not res["ok"]
    assert W.preview(data)["warnings"]
    # Plan-Änderungen ohne Einfluss auf Dateien sind erlaubt (z. B. mehr Runden)
    data = cfg.model_dump(mode="json")
    data["articulations"]["pedOff"]["round_robins"] = 4
    assert W.save(tmp_path / "x.yaml", data)["ok"]


def test_http_save_and_start(tmp_path):
    path = tmp_path / "p.yaml"
    out = {}
    t = threading.Thread(target=lambda: out.update(r=W.run_setup(path, port=18790, open_browser=False)))
    t.start()
    base = "http://127.0.0.1:18790"
    for _ in range(50):
        try:
            d = json.loads(urllib.request.urlopen(base + "/api/config", timeout=1).read())
            break
        except OSError:
            time.sleep(0.1)
    cfg = d["config"]
    cfg["project"]["output_dir"] = str(tmp_path)
    req = urllib.request.Request(base + "/api/save", data=json.dumps({"config": cfg, "action": "dry_run"}).encode(),
                                 method="POST")
    res = json.loads(urllib.request.urlopen(req, timeout=2).read())
    assert res["ok"] and res["starting"]
    t.join(timeout=5)
    action, c, port = out["r"]
    assert action == "dry_run" and port == 18790 and isinstance(c, Config)
    assert yaml.safe_load(path.read_text())["project"]["output_dir"] == str(tmp_path)
