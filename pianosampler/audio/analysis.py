"""Pegelberechnungen (dBFS)."""
from __future__ import annotations

import numpy as np

FLOOR_DB = -150.0


def to_db(x: float) -> float:
    if x <= 0:
        return FLOOR_DB
    return max(FLOOR_DB, 20.0 * float(np.log10(x)))


def peak_db(x: np.ndarray) -> float:
    if x.size == 0:
        return FLOOR_DB
    return to_db(float(np.max(np.abs(x))))


def rms_db(x: np.ndarray) -> float:
    if x.size == 0:
        return FLOOR_DB
    return to_db(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))))


def per_channel_peak_db(block: np.ndarray) -> list[float]:
    return [peak_db(block[:, i]) for i in range(block.shape[1])]


def per_channel_rms_db(block: np.ndarray) -> list[float]:
    return [rms_db(block[:, i]) for i in range(block.shape[1])]
