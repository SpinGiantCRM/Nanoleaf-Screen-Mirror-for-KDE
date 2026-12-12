#!/usr/bin/env python3
"""Structural and cipher-mode analysis of the NL82K2 firmware container.

Offline, standard-library only. No USB, network or device operation. It reads
local `.firmware` files passed on the command line and writes aggregates; no
image bytes are reproduced in the output.

Record framing (from vendor wiki revision 1):
    version(1) | big-endian block index(2) | data(56) | CRC-16(2) = 61 bytes

Usage:
    container_structure.py <dir-or-file>... > results.json
"""

from __future__ import annotations

import collections
import hashlib
import json
import pathlib
import random
import sys

RECORD = 61
HEADER = 3
DATA = 56


def load(paths: list[pathlib.Path]) -> list[tuple[str, int, bytes]]:
    records = []
    for path in paths:
        raw = path.read_bytes()
        if len(raw) % RECORD:
            raise SystemExit(f"{path.name}: length {len(raw)} is not a multiple of {RECORD}")
        for i in range(0, len(raw), RECORD):
            records.append((path.name, i // RECORD, raw[i : i + RECORD]))
    if not records:
        raise SystemExit("no records")
    return records


def duplicate_stats(blocks: list[bytes]) -> dict:
    counts = collections.Counter(blocks)
    return {
        "blocks": len(blocks),
        "distinct": len(counts),
        "duplicate_instances": sum(v - 1 for v in counts.values()),
        "max_multiplicity": max(counts.values()),
    }


def block_sweep(records: list[tuple[str, int, bytes]]) -> dict:
    """Duplicate-block census at several block sizes and two alignments.

    A random control of identical size and shape is run alongside, because the
    whole question is whether any repeat count exceeds chance.
    """
    out = {}
    for size in (4, 8, 16):
        for start in (HEADER, 0):
            blocks = []
            for _name, _idx, rec in records:
                pos = start
                while pos + size <= RECORD:
                    blocks.append(rec[pos : pos + size])
                    pos += size
            observed = duplicate_stats(blocks)
            rng = random.Random(0xC0DE)
            control = duplicate_stats([rng.randbytes(size) for _ in range(len(blocks))])
            out[f"size={size},start={start}"] = {
                "observed": observed,
                "random_control": control,
                "excess_duplicates": (
                    observed["duplicate_instances"] - control["duplicate_instances"]
                ),
            }
    return out


def position_independence(records: list[tuple[str, int, bytes]]) -> dict:
    """Does a data block's value depend on its position inside the record?

    Under ECB (or any mode that encrypts each block independently with the same
    key) an identical plaintext block produces an identical ciphertext block
    wherever it sits. Under CBC, or CTR with a position-dependent nonce, a
    repeated plaintext block produces *different* ciphertext at different
    positions, so cross-position value reuse is impossible.
    """
    positions: dict[bytes, set[int]] = collections.defaultdict(set)
    for _name, _idx, rec in records:
        for k in range(DATA // 8):
            positions[rec[HEADER + 8 * k : HEADER + 8 * (k + 1)]].add(k)
    reused = {block: sorted(ks) for block, ks in positions.items() if len(ks) > 1}
    rng = random.Random(0xBEEF)
    control_blocks = [rng.randbytes(8) for _ in range(len(records) * (DATA // 8))]
    control_counts = collections.Counter(control_blocks)
    return {
        "distinct_data_blocks": len(positions),
        "blocks_seen_at_multiple_positions": len(reused),
        "share_percent": round(100 * len(reused) / len(positions), 4),
        "random_control_duplicated_blocks": sum(1 for v in control_counts.values() if v > 1),
        "examples": [
            {"block_hex": b.hex(), "positions": ks}
            for b, ks in sorted(reused.items(), key=lambda kv: -len(kv[1]))[:6]
        ],
    }


def uniform_records(records: list[tuple[str, int, bytes]]) -> dict:
    """Records whose entire 56-byte data field is one repeated block.

    A constant plaintext block under ECB yields this; it is the closest thing to
    a known-plaintext candidate the files offer.
    """
    out = collections.defaultdict(list)
    for name, idx, rec in records:
        blocks = [rec[HEADER + 8 * k : HEADER + 8 * (k + 1)] for k in range(DATA // 8)]
        if len(set(blocks)) == 1:
            out[name].append({"record_index": idx, "block_hex": blocks[0].hex()})
    return dict(out)


def trailer_dependence(records: list[tuple[str, int, bytes]]) -> dict:
    """Is the trailer even a function of the stored record bytes?

    If two records share their whole 59 stored bytes they must share a trailer
    under any function of stored bytes. If they share data but differ in trailer,
    the trailer depends on something not visible in the data field.
    """
    by_data: dict[bytes, set[bytes]] = collections.defaultdict(set)
    for _name, _idx, rec in records:
        by_data[rec[HEADER : HEADER + DATA]].add(rec[-2:])
    shared = {d: t for d, t in by_data.items() if len(t) > 1}
    return {
        "data_fields": len(by_data),
        "data_fields_with_conflicting_trailers": len(shared),
        "conclusion": (
            "trailer is not a function of the data field alone"
            if shared
            else "no conflict observed; trailer may be a function of the data field"
        ),
    }


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    paths: list[pathlib.Path] = []
    for arg in sys.argv[1:]:
        p = pathlib.Path(arg)
        if p.is_dir():
            found = sorted(p.glob("*.firmware"))
            if not found:
                raise SystemExit(f"no .firmware files in {p}")
            paths += found
        elif p.is_file():
            paths.append(p)
        else:
            # A wrong path must fail loudly: an empty result is indistinguishable
            # from a clean scan and would silently weaken the evidence.
            raise SystemExit(f"path not found: {p}")

    records = load(paths)
    result = {
        "images": [
            {
                "name": p.name,
                "bytes": p.stat().st_size,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
            for p in paths
        ],
        "records": len(records),
        "block_sweep": block_sweep(records),
        "position_independence": position_independence(records),
        "uniform_data_records": uniform_records(records),
        "trailer_dependence": trailer_dependence(records),
        "note": (
            "Duplicate ciphertext blocks establish plaintext equality structure. "
            "Reuse across positions establishes position-independent block encryption. "
            "Neither yields plaintext, the key or the cipher."
        ),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
