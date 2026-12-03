import numpy as np
import soundfile as sf

from pianosampler.audio.recorder import Recorder, TakeSpec

SR = 48000
BS = 512


def tone(seconds, amp, decay=3.0, f=440.0):
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.exp(-decay * t) * np.sin(2 * np.pi * f * t)).astype(np.float32)


def feed_signal(rec, sig, nch=2):
    noise = np.random.default_rng(0).normal(0, 1e-4, size=(len(sig), nch)).astype(np.float32)
    x = noise + sig[:, None]
    for i in range(0, len(x), BS):
        rec.feed(x[i:i + BS])


def make(tmp_path, **kw):
    rec = Recorder(SR, 2, [0], preroll_s=0.5)
    results = []
    rec.on_done = results.append
    spec = TakeSpec(partial_paths=[tmp_path / "a.partial.wav", tmp_path / "b.partial.wav"],
                    onset_threshold_db=-50, stop_threshold_db=-60, silence_hold_s=0.3, tail_s=0.1, **kw)
    return rec, spec, results


def test_preroll_contains_attack(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=5)
    # Ton beginnt 0.2 s BEVOR scharf geschaltet wird
    feed_signal(rec, np.zeros(int(0.3 * SR), np.float32))
    feed_signal(rec, tone(0.2, 0.5, decay=0))
    rec.arm(spec)
    feed_signal(rec, tone(3, 0.5, decay=4)[int(0.2 * SR):])
    feed_signal(rec, np.zeros(SR, np.float32))
    assert results, "Take nicht abgeschlossen"
    r = results[0]
    assert r.onset_s is not None and r.onset_s < 0.5  # Anschlag liegt im Pre-Roll
    data, sr = sf.read(tmp_path / "a.partial.wav")
    assert sr == SR and sf.info(tmp_path / "a.partial.wav").subtype == "PCM_24"
    assert np.max(np.abs(data[: int(0.5 * SR)])) > 0.3


def test_silence_stop(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=30)
    feed_signal(rec, np.zeros(SR, np.float32))
    rec.arm(spec)
    feed_signal(rec, np.concatenate([np.zeros(SR // 4, np.float32), tone(4, 0.5, decay=4), np.zeros(2 * SR, np.float32)]))
    assert results[0].stop_reason == "silence"
    assert -7 < results[0].peak_db[0] < -5


def test_max_length(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=0.5)
    feed_signal(rec, np.zeros(SR, np.float32))
    rec.arm(spec)
    feed_signal(rec, tone(2, 0.5, decay=0))
    assert results[0].stop_reason == "max_length"
    assert results[0].duration_s < 1.5


def test_ringing_previous_note_is_not_an_onset(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=1.0)
    feed_signal(rec, tone(1.0, 0.8, decay=1))  # vorige Note klingt laut weiter (-1.9 dB -> ...)
    rec.arm(spec)
    prev_tail = tone(2.0, 0.8, decay=1)[SR:]
    new = np.zeros_like(prev_tail)
    new[SR // 2:] = tone(0.5, 0.05, decay=0)  # neuer, LEISER Anschlag nach 0.5 s? -> kein Sprung -> zählt nicht
    feed_signal(rec, prev_tail)
    assert not results  # kein Anschlag erkannt
    # jetzt ein echter neuer Anschlag deutlich lauter als der Ausklang
    feed_signal(rec, np.concatenate([tone(1.5, 0.9, decay=2), np.zeros(SR, np.float32)]))
    r = results[0]
    assert r.onset_s > 1.0
    assert r.peak_db[0] > -2


def test_no_onset_timeout(tmp_path):
    rec, spec, results = make(tmp_path, onset_timeout_s=0.5)
    rec.arm(spec)
    feed_signal(rec, np.zeros(2 * SR, np.float32))
    assert results[0].stop_reason == "no_onset"


def test_manual_stop_and_abort(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=30, auto_stop=False)
    rec.arm(spec)
    feed_signal(rec, tone(1, 0.5, decay=0))
    rec.request_stop()
    feed_signal(rec, np.zeros(SR // 2, np.float32))
    assert results[0].stop_reason == "manual"
    rec2, spec2, res2 = make(tmp_path / "x", max_length_s=30)
    rec2.arm(spec2)
    feed_signal(rec2, tone(0.5, 0.5))
    paths = rec2.abort()
    assert not res2 and not rec2.busy and paths[0].exists()


def test_write_error_reported(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=30)
    errors = []
    rec.on_error = errors.append
    rec.arm(spec)

    class Broken:
        def write(self, *_):
            raise OSError(28, "No space left on device")

        def close(self):
            pass

    rec._writers = [Broken(), Broken()]
    feed_signal(rec, tone(0.1, 0.5))
    assert errors and errors[0].errno == 28 and not rec.busy


def test_clip_detection(tmp_path):
    rec, spec, results = make(tmp_path, max_length_s=0.3)
    rec.arm(spec)
    feed_signal(rec, np.concatenate([tone(1, 1.0, decay=0) * 1.2, np.zeros(SR, np.float32)]))
    assert results[0].clipped[0]
    assert rec.meters().clip[0]
