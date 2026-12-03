from pianosampler.naming import SessionPaths, take_stem
from pianosampler.plan import build_plan


def test_stem_matches_requested_scheme(small_cfg):
    cfg = small_cfg(project={"name": "Piano"}, notes={"start": "C3", "end": "C3"}, dynamics={"layers": 8})
    s = [x for x in build_plan(cfg) if x.layer == 4 and x.rr == 2 and x.articulation == "pedOff"][0]
    assert take_stem(cfg, s, "closeL") == "Piano_C3_n048_v04_rr2_pedOff_closeL"


def test_sharp_note_filename(small_cfg):
    cfg = small_cfg(notes={"start": "C#3", "end": "C#3"})
    s = build_plan(cfg)[0]
    assert take_stem(cfg, s, "room").startswith("T_Cs3_n049_")


def test_all_filenames_unique(small_cfg):
    cfg = small_cfg()
    p = SessionPaths.for_config(cfg)
    files = [p.take_file(cfg, s, m) for s in build_plan(cfg) for m in cfg.audio.mics]
    assert len(files) == len(set(files))
    f = files[0]
    assert f.parts[-4:-1] == ("raw", "closeL", "pedOff")


def test_rejected_path(small_cfg):
    cfg = small_cfg()
    p = SessionPaths.for_config(cfg)
    f = p.take_file(cfg, build_plan(cfg)[0], "closeL")
    r = p.rejected_file(f, "abc")
    assert p.rel(r) == f"rejected/closeL/pedOff/{f.stem}__abc.wav"
    assert SessionPaths.partial(f).name == f.stem + ".partial.wav"
