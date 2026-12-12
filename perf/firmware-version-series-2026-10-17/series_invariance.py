#!/usr/bin/env python3
"""Five-way invariance across the NL82K2 container series.

Offline, standard library only. No USB, network or device operation. Reads local
`.firmware` files and emits aggregates; no ciphertext or plaintext is reproduced
except block positions and counts.

Why a five-way view, when pairwise diffs already exist
-----------------------------------------------------
The 16 October analysis compared the five images two at a time. A pairwise view
cannot answer the question the recovery plan actually depends on:

    is there any part of the image that never changes across the whole release
    series?

Under ECB with one fixed key, identical ciphertext at the same (record index,
sub-block) means identical *plaintext*. So a position that is identical in all
five versions is a byte range whose content has survived every release. If the
firmware carried board-revision-specific data anywhere, that data is a candidate
for such a range -- and the fraction of the image that is *not* invariant bounds
how much board-specific content could exist at all.

CRC gate
--------
A CRC is affine, and `init`/`xorout` cancel in a difference, so for two
equal-length messages

    CRC(M1) ^ CRC(M2) = CRC(M1 ^ M2)

depends only on the difference. Two records with byte-identical data, the same
index and different version bytes therefore have a trailer XOR that is a pure
function of the version pair -- it can be predicted with no plaintext at all.
`0x11 -> 0x12` must give `0x03f0` and `0x13 -> 0x14` must give `0x06b0` under the
recovered CRC-16 (reflected `0x8005`, init `0xFFFF`, xorout `0`). This script
re-derives both from scratch and then applies the prediction to every version
pair, not only the two that happen to contain identical records.

If the self-test fails, no negative result from this file is meaningful.

Usage
-----
    series_invariance.py <dir-or-file>... > results.json
    series_invariance.py --self-test
"""

from __future__ import annotations

import collections
import hashlib
import itertools
import json
import pathlib
import sys

RECORD = 61
VERSION_OFF = 0
INDEX_OFF = 1
DATA_OFF = 3
DATA = 56
TRAILER_OFF = 59
BLOCK = 8
NBLOCK = DATA // BLOCK  # 7

CRC_POLY_REFLECTED = 0xA001  # reflected 0x8005
CRC_INIT = 0xFFFF
CRC_XOROUT = 0x0000

ORDER = ["1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0"]

# Trailer deltas independently recovered on 16 October; used only as a gate.
KNOWN_DELTAS = {
    ("0x11", "0x12"): 0x03F0,
    ("0x13", "0x14"): 0x06B0,
}


def crc16_lsb(data: bytes, poly: int = CRC_POLY_REFLECTED, init: int = CRC_INIT) -> int:
    crc = init
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
    return crc ^ CRC_XOROUT


def predicted_delta(va: int, vb: int, length: int = RECORD - 2) -> int:
    """Trailer XOR for two equal-length messages differing only in their version byte."""
    base = bytearray(length)
    base[0] = va
    other = bytearray(base)
    other[0] = vb
    return crc16_lsb(bytes(base)) ^ crc16_lsb(bytes(other))


def load_images(paths: list[pathlib.Path]) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for path in paths:
        candidates = sorted(path.glob("*.firmware")) if path.is_dir() else [path]
        for item in candidates:
            label = item.stem  # "1.5.0"
            raw = item.read_bytes()
            if len(raw) % RECORD:
                raise SystemExit(f"{item.name}: length {len(raw)} is not a multiple of {RECORD}")
            if label in found and found[label] != raw:
                raise SystemExit(f"{label}: two different files with the same version label")
            found[label] = raw
    missing = [v for v in ORDER if v not in found]
    if missing:
        raise SystemExit(f"missing versions: {', '.join(missing)}")
    return {v: found[v] for v in ORDER}


def describe(raw: bytes) -> dict:
    n = len(raw) // RECORD
    versions = collections.Counter(raw[i * RECORD + VERSION_OFF] for i in range(n))
    if len(versions) != 1:
        raise SystemExit("record version byte is not uniform within an image")

    def index_of(i: int) -> int:
        off = i * RECORD + INDEX_OFF
        return int.from_bytes(raw[off : off + 2], "big")

    index_ok = all(index_of(i) == i for i in range(n))
    if not index_ok:
        raise SystemExit("record index field does not run 0..n-1")
    return {
        "bytes": len(raw),
        "records": n,
        "version_byte": f"0x{next(iter(versions)):02x}",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "index_field_sequential": True,
    }


def data_blocks(raw: bytes, n: int) -> list[tuple[bytes, ...]]:
    """Per-record tuple of the seven 8-byte data sub-blocks."""
    out = []
    for i in range(n):
        base = i * RECORD + DATA_OFF
        out.append(tuple(raw[base + BLOCK * k : base + BLOCK * (k + 1)] for k in range(NBLOCK)))
    return out


def trailer(raw: bytes, i: int) -> int:
    off = i * RECORD + TRAILER_OFF
    return int.from_bytes(raw[off : off + 2], "big")


def five_way(images: dict[str, bytes]) -> dict:
    n = min(len(raw) // RECORD for raw in images.values())
    per_version = {v: data_blocks(raw, n) for v, raw in images.items()}

    invariant_positions = 0
    invariant_list: list[tuple[int, int]] = []
    per_record_invariant = collections.Counter()
    for i in range(n):
        for k in range(NBLOCK):
            values = {per_version[v][i][k] for v in ORDER}
            if len(values) == 1:
                invariant_positions += 1
                invariant_list.append((i, k))
                per_record_invariant[i] += 1

    mostly_invariant = [
        {"record": i, "invariant_blocks": c}
        for i, c in sorted(per_record_invariant.items(), key=lambda kv: (-kv[1], kv[0]))
        if c >= 4
    ]

    # For each invariant-across-versions record with one varying block, group the
    # versions that share a ciphertext value. Labels only; no ciphertext emitted.
    variant_groups: list[dict] = []
    for i in range(n):
        distinct = [len({per_version[v][i][k] for v in ORDER}) for k in range(NBLOCK)]
        varying = [k for k, c in enumerate(distinct) if c > 1]
        if len(varying) != 1 or NBLOCK - len(varying) < 4:
            continue
        k = varying[0]
        buckets: dict[bytes, list[str]] = collections.defaultdict(list)
        for v in ORDER:
            buckets[per_version[v][i][k]].append(v)
        variant_groups.append(
            {
                "record": i,
                "block": k,
                "variant_groups": sorted(sorted(g) for g in buckets.values()),
            }
        )

    total_positions = n * NBLOCK

    def distinct_at(i: int, k: int) -> int:
        return len({per_version[v][i][k] for v in ORDER})

    invariant_records = [i for i in range(n) if all(distinct_at(i, k) == 1 for k in range(NBLOCK))]
    fully_varying = [i for i in range(n) if all(distinct_at(i, k) > 1 for k in range(NBLOCK))]

    # Control: rotate one version's record index, breaking alignment.
    rotated = {v: per_version[v] for v in ORDER}
    rotated["1.3.0"] = per_version["1.3.0"][1:] + per_version["1.3.0"][:1]
    control_invariant = 0
    for i in range(n):
        for k in range(NBLOCK):
            if len({rotated[v][i][k] for v in ORDER}) == 1:
                control_invariant += 1

    head = {}
    for i in (0, 1, 2):
        head[f"record_{i}"] = {
            f"block_{k}": {
                "distinct_across_5": len({per_version[v][i][k] for v in ORDER}),
                "invariant": len({per_version[v][i][k] for v in ORDER}) == 1,
            }
            for k in range(NBLOCK)
        }

    return {
        "common_records_compared": n,
        "positions_compared": total_positions,
        "invariant_positions_in_all_5": invariant_positions,
        "invariant_position_list": [f"{i}:{k}" for i, k in invariant_list],
        "mostly_invariant_records": mostly_invariant,
        "single_field_records": variant_groups,
        "invariant_fraction": round(invariant_positions / total_positions, 6),
        "varying_fraction": round(1 - invariant_positions / total_positions, 6),
        "fully_invariant_records": len(invariant_records),
        "fully_invariant_record_indices": invariant_records[:32],
        "fully_invariant_record_indices_count": len(invariant_records),
        "records_wrong_in_every_position": len(fully_varying),
        "control_index_rotated_invariant_positions": control_invariant,
        "head": head,
    }


def crc_self_test() -> dict:
    """Gate the CRC model with no image bytes at all."""
    checks: dict[str, dict] = {}
    for (va, vb), expected in KNOWN_DELTAS.items():
        got = predicted_delta(int(va, 16), int(vb, 16))
        checks[f"{va}->{vb}"] = {
            "predicted": f"0x{got:04x}",
            "expected": f"0x{expected:04x}",
            "pass": got == expected,
        }

    # A wrong polynomial must not reproduce the same delta.
    base = bytearray(RECORD - 2)
    base[0] = 0x11
    alt = bytearray(base)
    alt[0] = 0x12
    wrong_delta = crc16_lsb(bytes(base), poly=0x1021) ^ crc16_lsb(bytes(alt), poly=0x1021)
    checks["wrong_poly_0x1021_rejects"] = {
        "predicted": f"0x{wrong_delta:04x}",
        "expected": "not 0x03f0",
        "pass": wrong_delta != 0x03F0,
    }
    return checks


def crc_gate(images: dict[str, bytes]) -> dict:
    self_test = crc_self_test()
    ok = all(entry["pass"] for entry in self_test.values())

    pairs = {}
    for va, vb in itertools.combinations(ORDER, 2):
        ra, rb = images[va], images[vb]
        n = min(len(ra), len(rb)) // RECORD
        delta = predicted_delta(ra[VERSION_OFF], rb[VERSION_OFF])
        identical = 0
        matched = 0
        mismatched: list[int] = []
        for i in range(n):
            base_a = i * RECORD + DATA_OFF
            base_b = i * RECORD + DATA_OFF
            if ra[base_a : base_a + DATA] == rb[base_b : base_b + DATA]:
                identical += 1
                if trailer(ra, i) ^ trailer(rb, i) == delta:
                    matched += 1
                else:
                    mismatched.append(i)
        pairs[f"{va}->{vb}"] = {
            "records_with_identical_data": identical,
            "trailer_matches_prediction": matched,
            "trailer_mismatches": len(mismatched),
            "mismatch_indices": mismatched[:16],
            "predicted_trailer_xor": f"0x{delta:04x}",
        }
    return {"self_test": self_test, "self_test_pass": ok, "pairs": pairs}


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__.strip())
        return 0
    if argv[0] == "--self-test":
        checks = crc_self_test()
        gates = {k: v["pass"] for k, v in checks.items()}
        print(json.dumps({"checks": checks, "pass": all(gates.values())}, indent=2))
        return 0 if all(gates.values()) else 1

    images = load_images([pathlib.Path(p) for p in argv])
    inventory = {v: describe(raw) for v, raw in images.items()}
    gate = crc_gate(images)
    if not gate["self_test_pass"]:
        raise SystemExit("CRC self-test failed; refusing to report invariance results")

    out = {
        "inventory": inventory,
        "five_way_invariance": five_way(images),
        "crc_gate": gate,
        "notes": {
            "ciphertext_reproduced": False,
            "plaintext_recovered": False,
            "device_operation": False,
        },
    }
    json.dump(out, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
