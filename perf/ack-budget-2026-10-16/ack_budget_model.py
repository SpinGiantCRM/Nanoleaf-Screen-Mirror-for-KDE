#!/usr/bin/env python3
"""Decompose the ~21 ms full-frame USB transaction from measured evidence.

Bounded, standard-library only. It reads only two pinned local evidence files
already committed in this repository:

  * perf/usb-positions-2026-10-16/summary.json   (48-zone frames, varying the
    number of lit zones at two raw neutral codes)
  * perf/ack-path-2026-10-16/summary.json        (48-zone full frames comparing
    host submission paths, pacing, brightness and packet shapes)

It opens no socket, takes no device adapter, and performs no USB operation. The
"baud hypothesis" row is arithmetic on the measured per-zone cost, not a claim
about the controller's internal bus.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

POSITIONS = Path(__file__).resolve().parents[1] / "usb-positions-2026-10-16" / "summary.json"
ACK_PATH = Path(__file__).resolve().parents[1] / "ack-path-2026-10-16" / "summary.json"

# 3 bytes at 115200 baud, 8N1 (10 bits per byte).
BAUD_115200_US = 3 * 10 / 115_200 * 1e6


def p50(case: dict, field: str) -> float:
    return case[field]["p50"]


def positions_rows() -> list[dict]:
    doc = json.loads(POSITIONS.read_text())
    rows = []
    for case in doc["cases"]:
        if case.get("reverse_pass"):
            continue
        rows.append(
            {
                "pattern": case["pattern"],
                "code": case["raw_neutral_code"],
                "active": case["active_zones"],
                "ack_ms": p50(case, "ack_wait_ms"),
                "write_ms": p50(case, "host_write_ms"),
                "total_ms": p50(case, "total_ms"),
            }
        )
    return rows


def fit(rows: list[dict]) -> dict:
    """Fit ack_ms = floor + k * (active - 1) per raw code, floor from active==0."""
    out = {}
    for code in sorted({r["code"] for r in rows}):
        group = [r for r in rows if r["code"] == code]
        floor = next(r["ack_ms"] for r in group if r["active"] == 0)
        points = [r for r in group if r["active"] > 1]
        # Least squares through the origin on x = active - 1.
        num = sum((r["active"] - 1) * (r["ack_ms"] - floor) for r in points)
        den = sum((r["active"] - 1) ** 2 for r in points)
        k = num / den
        residuals = {
            f"{r['pattern']}": round(r["ack_ms"] - (floor + k * (r["active"] - 1)), 4)
            for r in group
            if r["active"] > 0
        }
        free_zone = next(
            (r["ack_ms"] for r in group if r["active"] == 1), None
        )
        out[str(code)] = {
            "active_zero_ack_ms": round(floor, 4),
            "single_zone_ack_ms": round(free_zone, 4) if free_zone else None,
            "ms_per_active_zone_above_first": round(k, 4),
            "ms_per_zone_as_us": round(k * 1000, 1),
            "residuals_ms": residuals,
        }
    return out


def main() -> None:
    rows = positions_rows()
    fits = fit(rows)
    ack_doc = json.loads(ACK_PATH.read_text())

    # Live 48-zone full-strip frame: 3 host reports plus the controller reply.
    full = next(r for r in rows if r["active"] == 48 and r["code"] == 64)
    write_ms = full["write_ms"]
    ack_ms = full["ack_ms"]
    floor = fits["64"]["active_zero_ack_ms"]
    per_zone = fits["64"]["ms_per_active_zone_above_first"]

    budget = {
        "total_transaction_ms": round(full["total_ms"], 3),
        "host_writes_ms": round(write_ms, 3),
        "host_writes_share": round(write_ms / full["total_ms"], 4),
        "controller_ack_ms": round(ack_ms, 3),
        "controller_ack_share": round(ack_ms / full["total_ms"], 4),
        "ack_fixed_floor_ms": round(floor, 3),
        "ack_per_active_zone_ms": round(per_zone, 4),
        "ack_led_output_ms_47_zones": round(per_zone * 47, 3),
        "implied_zone_ms_47": round((ack_ms - floor) / 47, 4),
    }

    baud = {
        "three_bytes_8n1_at_115200_us": round(BAUD_115200_US, 1),
        "measured_zone_us_code64": round((ack_ms - floor) / 47 * 1000, 1),
        "measured_zone_us_code8": round(
            (fits["8"]["ms_per_active_zone_above_first"]) * 1000, 1
        ),
        "ws2812_class_zone_us": 30.0,
        "ratio_measured_to_ws2812_code64": round(
            ((ack_ms - floor) / 47 * 1000) / 30.0, 2
        ),
    }

    result = {
        "scope": "Decomposition of measured 48-zone full-frame transactions; no new hardware work",
        "positions_rows": rows,
        "fits_by_raw_code": fits,
        "live_full_frame_budget": budget,
        "per_zone_rate_and_baud_arithmetic": baud,
        "ack_path_reference": {
            "completed_measured_colour_commands": ack_doc.get(
                "completed_measured_colour_commands"
            ),
            "final_operator_sha256": ack_doc.get("final_operator_sha256"),
        },
    }
    print(json.dumps(result, indent=2))

    print("budget for one 48-zone full-strip frame:", file=sys.stderr)
    for key, value in budget.items():
        print(f"  {key:34s} {value}", file=sys.stderr)
    print("per-zone rate:", file=sys.stderr)
    for key, value in baud.items():
        print(f"  {key:34s} {value}", file=sys.stderr)


if __name__ == "__main__":
    main()
