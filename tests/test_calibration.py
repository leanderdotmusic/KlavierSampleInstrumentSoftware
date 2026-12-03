import pytest

from pianosampler.calibration import IN, LOUD, SOFT, Calibration, build_calibration_plan


def cal():
    meas = []
    for midi, offset in ((48, 2.0), (72, -2.0)):
        for layer, center in enumerate([-40, -30, -20, -10], start=1):
            for d in (-1, 0, 1):
                meas.append((midi, layer, center + offset + d))
    return Calibration.from_measurements(meas, 4, "peak")


def test_ranges_are_midpoints():
    c = cal()
    lo, hi = c.range_for(48, 2)
    assert (lo, hi) == pytest.approx((-33.0, -23.0))
    lo1, hi1 = c.range_for(48, 1)
    assert hi1 == pytest.approx(lo) and lo1 == pytest.approx(-43.0)
    assert c.range_for(48, 4)[1] <= 0.0


def test_interpolation_between_anchors():
    c = cal()
    assert c.centers_for(60)[1] == pytest.approx(-30.0)
    assert c.centers_for(30)[1] == pytest.approx(-28.0)  # außerhalb: Randwert


def test_evaluate():
    c = cal()
    assert c.evaluate(60, 2, -30)[0] == IN
    s, d, _ = c.evaluate(60, 2, -40)
    assert s == SOFT and d < 0
    assert c.evaluate(60, 2, -10)[0] == LOUD


def test_warns_on_non_monotonic():
    meas = [(60, 1, -20), (60, 2, -30)]
    c = Calibration.from_measurements(meas, 2, "peak")
    assert c.warnings


def test_incomplete_raises():
    with pytest.raises(ValueError):
        Calibration.from_measurements([(60, 1, -20)], 2, "peak")


def test_roundtrip(tmp_path):
    c = cal()
    c.save(tmp_path / "c.json")
    c2 = Calibration.load(tmp_path / "c.json")
    assert c2.range_for(60, 3) == pytest.approx(c.range_for(60, 3))


def test_plan():
    p = build_calibration_plan(["A1", "C4"], 4, ["pp", "p", "f", "ff"], 3)
    assert len(p) == 2 * 4 * 3 and p[0].articulation == "calib"
