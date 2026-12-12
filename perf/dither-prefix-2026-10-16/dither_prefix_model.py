#!/usr/bin/env python3
"""Model how the eight-phase dither affects shortened-prefix selection.

Bounded, standard-library only. No USB, network, firmware file, GPU or capture
input: every target below is generated. It mirrors `pipeline::quantize`,
`pipeline::quantize_acknowledged`, `pipeline::quantize_stable` and
`Updates::length` so the two prefix-selection bases can be compared offline.

The measured per-zone cost model comes from the acknowledged short-payload
probe on the physical 48-zone NL82K2 (1 zone ~3.0 ms, 48 zones ~19-21 ms total
transaction), i.e. roughly 3.0 ms + 0.383 ms per additional zone. That is a
fitted model over earlier measurements, not a new hardware measurement.
"""

from __future__ import annotations

import json
import math
import random
import sys

ZONES = 48
FLOOR_MS = 3.0
PER_ZONE_MS = 0.383


def round_ties_even(value: float) -> int:
    """Rust f32::round_ties_even for the non-negative range used here."""
    floor = math.floor(value)
    diff = value - floor
    if diff > 0.5:
        return floor + 1
    if diff < 0.5:
        return floor
    return floor if floor % 2 == 0 else floor + 1


def quantize_channel(value: float, dither: bool, frame: int, zone: int) -> int:
    if value <= 0.0:
        return 0
    phase = (frame + zone * 3) % 8
    noise = ((phase + 0.5) / 8.0 - 0.5) if dither else 0.0
    return max(0, min(255, round_ties_even(value + noise)))


def quantize(rgb: tuple[float, float, float], dither: bool, frame: int, zone: int):
    if rgb == (0.0, 0.0, 0.0):
        return (0, 0, 0)
    return tuple(quantize_channel(c, dither, frame, zone) for c in rgb)


def dithered(target, acknowledged: int):
    """quantize_acknowledged: the bytes actually written to the wire."""
    frame = acknowledged % 8
    return [quantize(v, True, frame, i) for i, v in enumerate(target)]


def stable(target):
    """quantize_stable: the dither-independent key used for prefix selection."""
    return [quantize(v, False, 0, 0) for v in target]


def prefix(previous, reference):
    last = None
    for i, (a, b) in enumerate(zip(previous, reference, strict=True)):
        if a != b:
            last = i
    return 1 if last is None else last + 1


def prefixes_for(target, basis, frames=64):
    """Mirror Updates::length() for one static target across `frames` updates.

    The comparison is always against the *previous reference of the same kind*:
    the byte-exact basis compares dithered bytes, the keyed basis compares
    dither-independent keys. The device then holds the transmitted prefix of
    the dithered frame plus the retained suffix, which is what makes a keyed
    omission correct.
    """
    key = stable(target)
    keyed = basis == "keyed"
    out = []
    previous_reference = None
    for acknowledged in range(frames):
        reference = key if keyed else dithered(target, acknowledged)
        out.append(
            len(target)
            if previous_reference is None
            else prefix(previous_reference, reference)
        )
        previous_reference = reference
    return out[1:]


def transaction_ms(zones: int) -> float:
    return FLOOR_MS + PER_ZONE_MS * max(0, zones - 1)


def measure(name, target):
    row = {"target": name}
    for basis in ("byte-exact", "keyed"):
        values = prefixes_for(target, basis)
        mean = sum(values) / len(values)
        row[basis] = {
            "mean_prefix_zones": round(mean, 2),
            "full_frame_fraction": round(values.count(ZONES) / len(values), 4),
            "mean_transaction_ms": round(transaction_ms(mean), 2),
        }
    return row


def main() -> None:
    random.seed(20261016)
    targets = {
        "uniform integer grey 128": [(128.0, 128.0, 128.0)] * ZONES,
        "uniform fractional grey 128.4": [(128.4, 128.4, 128.4)] * ZONES,
        "uniform dim fractional 24.7": [(24.7, 24.7, 24.7)] * ZONES,
        "fractional gradient": [
            (8.0 + i * 5.3, 8.0 + i * 5.3, 8.0 + i * 5.3) for i in range(ZONES)
        ],
        "random calibrated colour": [
            (random.uniform(0, 255), random.uniform(0, 255), random.uniform(0, 255))
            for _ in range(ZONES)
        ],
    }
    mostly_black = [(0.0, 0.0, 0.0)] * ZONES
    mostly_black[3] = (30.4, 10.2, 8.6)
    mostly_black[44] = (5.5, 5.5, 5.5)
    targets["mostly black, two lit zones"] = mostly_black

    rows = [measure(name, target) for name, target in targets.items()]
    result = {
        "model": "eight-phase dither versus shortened-prefix selection",
        "generated_only": True,
        "zones": ZONES,
        "frames": 64,
        "transaction_ms_model": {
            "formula": "3.0 + 0.383 * (zones - 1)",
            "source": "measured acknowledged short-payload probe, 48-zone NL82K2",
        },
        "rows": rows,
    }
    # JSON on stdout so it can be redirected straight into results.json;
    # the human-readable summary goes to stderr.
    print(json.dumps(result, indent=2))
    print("summary (mean prefix zones / mean transaction ms):", file=sys.stderr)
    for row in rows:
        print(
            f"  {row['target']:32s} "
            f"byte-exact {row['byte-exact']['mean_prefix_zones']:5.1f} "
            f"({row['byte-exact']['mean_transaction_ms']:5.1f} ms) | "
            f"keyed {row['keyed']['mean_prefix_zones']:5.1f} "
            f"({row['keyed']['mean_transaction_ms']:5.1f} ms)",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
