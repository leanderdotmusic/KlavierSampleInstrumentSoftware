from pianosampler.plan import build_plan, estimate_total_seconds, max_length_for, sampled_notes


def test_counts(small_cfg):
    cfg = small_cfg()
    slots = build_plan(cfg)
    # 2 Noten (C4, E4) x [3 Layer x 2 RR pedOff + 3 x 1 pedOn + 2 Release]
    assert sampled_notes(cfg) == [60, 64]
    assert len(slots) == 2 * (6 + 3 + 2)
    assert len({s.id for s in slots}) == len(slots)


def test_default_order_note_first(small_cfg):
    slots = build_plan(small_cfg())
    first = slots[:11]
    assert all(s.midi == 60 for s in first)
    assert [s.articulation for s in first] == ["pedOff"] * 6 + ["pedOn"] * 3 + ["release"] * 2
    assert [(s.layer, s.rr) for s in first[:6]] == [(1, 1), (1, 2), (2, 1), (2, 2), (3, 1), (3, 2)]


def test_custom_order(small_cfg):
    cfg = small_cfg(order={"nesting": ["articulation", "layer", "note", "rr"], "note_direction": "descending",
                           "articulation_order": ["pedOn", "pedOff", "release"]})
    slots = build_plan(cfg)
    assert slots[0].articulation == "pedOn" and slots[0].midi == 64 and slots[0].layer == 1
    assert slots[1].midi == 60
    assert slots[-1].articulation == "release"


def test_layer_subset_and_velocity(small_cfg):
    cfg = small_cfg(articulations={"pedOn": {"round_robins": 1, "layers": [3]}})
    on = [s for s in build_plan(cfg) if s.articulation == "pedOn"]
    assert {s.layer for s in on} == {3}
    assert (on[0].vel_lo, on[0].vel_hi) == (85, 127)


def test_release_slots(small_cfg):
    rel = [s for s in build_plan(small_cfg()) if s.articulation == "release"]
    assert [(s.layer, s.play_layer, s.dynamic) for s in rel[:2]] == [(1, 1, "p"), (2, 3, "f")]
    assert rel[0].vel_lo == 1 and rel[1].vel_hi == 127
    assert rel[0].hold_s == 0.5


def test_length_interpolation(small_cfg):
    cfg = small_cfg(durations={"max_length_s": {"A0": 40, "C8": 6}})
    assert max_length_for(cfg, 21) == 40
    assert max_length_for(cfg, 108) == 6
    assert 6 < max_length_for(cfg, 60) < 40
    pedal = [s for s in build_plan(cfg) if s.articulation == "pedOn"][0]
    off = [s for s in build_plan(cfg) if s.articulation == "pedOff"][0]
    assert pedal.max_length_s > off.max_length_s


def test_estimate_positive(small_cfg):
    cfg = small_cfg()
    assert estimate_total_seconds(cfg, build_plan(cfg)) > 0


def test_full_piano_minor_thirds():
    from pianosampler.config import Config
    cfg = Config()
    assert len(sampled_notes(cfg)) == 30
    slots = build_plan(cfg)
    assert len([s for s in slots if s.articulation == "pedOff"]) == 30 * 8 * 3
