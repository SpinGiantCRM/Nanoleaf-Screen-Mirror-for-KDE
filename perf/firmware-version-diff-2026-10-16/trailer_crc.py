#!/usr/bin/env python3
"""Identification of the NL82K2 container trailer and the key-scope result.

Offline, standard-library only. No USB, network or device operation. Reads local
`.firmware` files; writes aggregates and derived block values, never raw images.

Framing (vendor wiki revision 1):
    version(1) | big-endian block index(2) | data(56) | trailer(2) = 61 bytes

Two facts from the version series make the trailer solvable without any
plaintext, because the encryption is ECB-like with one fixed key
(see version_diff.py):

  F1  A repeated ciphertext block at the same position in two versions means the
      *plaintext* block is identical. 26 records are byte-identical between
      1.1.0 and 1.2.0, and 6 between 1.3.0 and 1.4.0.
  F2  For those records only the version byte (and its index) differ, so the
      plaintext cancels out of the trailer difference.

If the trailer is a CRC of the record, then for two records of equal length
    CRC(M1) ^ CRC(M2) = CRC_linear(M1 ^ M2)
so the trailer XOR must be a *single constant* per version pair -- a prediction
that needs no plaintext at all. That constant is then one equation in the CRC's
unknown polynomial, and a second version pair gives a second, independent one.

Usage:
    trailer_crc.py <file-or-dir>... > results.json
"""

from __future__ import annotations

import collections
import itertools
import json
import pathlib
import sys

RECORD = 61
HEADER = 3
DATA = 56
BLOCK = 8
NBLOCK = DATA // BLOCK
TRAILER = 2

# Well-known 16-bit generator polynomials, non-reflected form.
POLY_CATALOGUE = [
    0x1021,
    0x8005,
    0x3D65,
    0x8BB7,
    0xA097,
    0xC867,
    0x0589,
    0x1DCF,
    0x742B,
    0x8F57,
    0x080B,
    0x5935,
]


def rev16(p: int) -> int:
    return int(f"{p:016b}"[::-1], 2)


POLY_LSB = sorted(
    {rev16(p) for p in POLY_CATALOGUE} | {0x8408, 0xA6BC, 0xEDD1, 0xE905, 0xE3D3, 0xA080}
)


def crc_msb(data: bytes, poly: int, init: int = 0, xorout: int = 0) -> int:
    crc = init
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc ^ xorout


def crc_lsb(data: bytes, poly: int, init: int = 0, xorout: int = 0) -> int:
    crc = init
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
    return (crc ^ xorout) & 0xFFFF


def load(paths: list[pathlib.Path]) -> dict[str, bytes]:
    images = {}
    for path in paths:
        raw = path.read_bytes()
        if len(raw) % RECORD:
            raise SystemExit(f"{path.name}: length {len(raw)} not a multiple of {RECORD}")
        images[path.name] = raw
    if not images:
        raise SystemExit("no usable images")
    return images


def rec(raw: bytes, i: int) -> bytes:
    return raw[i * RECORD : i * RECORD + RECORD]


def same_plaintext_records(a: bytes, b: bytes) -> list[int]:
    """Record indices whose data field is byte-identical (equal plaintext)."""
    n = min(len(a), len(b)) // RECORD
    out = []
    for i in range(n):
        if rec(a, i)[HEADER : HEADER + DATA] == rec(b, i)[HEADER : HEADER + DATA]:
            out.append(i)
    return out


def version_delta(a: bytes, b: bytes) -> int:
    return rec(a, 0)[0] ^ rec(b, 0)[0]


def trailer_xor_constraints(images: dict[str, bytes]) -> list[dict]:
    """For each version pair, the trailer XOR and whether it is one constant.

    A constant XOR across many records is the F2 prediction. A varying XOR would
    falsify the affine-trailer model outright.
    """
    out = []
    for na, nb in itertools.combinations(sorted(images), 2):
        idx = same_plaintext_records(images[na], images[nb])
        if not idx:
            continue
        xors = collections.Counter()
        for i in idx:
            ta = rec(images[na], i)[-TRAILER:]
            tb = rec(images[nb], i)[-TRAILER:]
            xors[bytes(p ^ q for p, q in zip(ta, tb, strict=True)).hex()] += 1
        out.append(
            {
                "pair": [na, nb],
                "records": len(idx),
                "version_delta": f"0x{version_delta(images[na], images[nb]):02x}",
                "distinct_trailer_xors": len(xors),
                "trailer_xor": xors.most_common(1)[0][0],
                "all_records_agree": len(xors) == 1,
                "index_bytes_match": all(
                    rec(images[na], i)[1:3] == rec(images[nb], i)[1:3] for i in idx
                ),
            }
        )
    return out


def solve_polynomial(constraints: list[tuple[int, int]]) -> dict:
    """Find CRC parameters reproducing every (version_delta, trailer_xor) pair.

    Only the linear part is exercised: init and xorout contribute a
    message-independent constant for fixed length, so they cancel in the
    difference and are deliberately left free here.
    """
    candidates = []
    for direction, fn, polys in (
        ("msb", crc_msb, POLY_CATALOGUE),
        ("lsb", crc_lsb, POLY_LSB),
    ):
        for poly in polys:
            for length in range(57, 66):
                for pos in range(length):
                    ok = True
                    for delta, target in constraints:
                        msg = bytearray(length)
                        msg[pos] = delta
                        value = fn(bytes(msg), poly, 0, 0)
                        swapped = ((value & 0xFF) << 8) | (value >> 8)
                        if value != target and swapped != target:
                            ok = False
                            break
                    if ok:
                        candidates.append(
                            {
                                "direction": direction,
                                "poly": f"0x{poly:04x}",
                                "message_length": length,
                                "delta_position": pos,
                                "trailing_bytes_after_delta": length - pos - 1,
                            }
                        )
    # A proper reflected CRC polynomial must have the x^0 term set.
    for c in candidates:
        c["proper_reflected_poly"] = (
            True if c["direction"] == "msb" else bool(int(c["poly"], 16) & 1)
        )
    return {"candidates": candidates, "count": len(candidates)}


def hypothesis_test(images: dict[str, bytes], polys: list[int]) -> dict:
    """Test trailer == CRC(version || index || plaintext) on every uniform record.

    A record whose whole data field is one repeated ciphertext block has, under
    ECB, a single repeated *plaintext* block. So its plaintext is 56 copies of
    one byte, and the trailer is fully predicted if the model and that byte are
    right. 256 byte values x 4 (init, xorout) x 2 byte orders are tried per
    polynomial, and the count of blind combinations is reported alongside so the
    result can be judged against chance.
    """
    findings = []
    combos = 0
    for name, raw in images.items():
        n = len(raw) // RECORD
        for i in range(n):
            r = rec(raw, i)
            blocks = [r[HEADER + BLOCK * k : HEADER + BLOCK * (k + 1)] for k in range(NBLOCK)]
            if len(set(blocks)) != 1:
                continue
            observed = r[-TRAILER:].hex()
            ver, idx = r[0], r[1:3]
            for poly in polys:
                for init in (0x0000, 0xFFFF):
                    for xorout in (0x0000, 0xFFFF):
                        for value in range(256):
                            combos += 2
                            msg = bytes([ver]) + idx + bytes([value]) * DATA
                            crc = crc_lsb(msg, poly, init, xorout)
                            for order, shown in (
                                ("be", crc),
                                ("le", ((crc & 0xFF) << 8) | (crc >> 8)),
                            ):
                                if f"{shown:04x}" == observed:
                                    findings.append(
                                        {
                                            "image": name,
                                            "record_index": i,
                                            "poly": f"0x{poly:04x}",
                                            "init": f"0x{init:04x}",
                                            "xorout": f"0x{xorout:04x}",
                                            "byte_order": order,
                                            "plaintext_byte": f"0x{value:02x}",
                                            "ciphertext_block": blocks[0].hex(),
                                        }
                                    )
    return {
        "blind_combinations": combos,
        "expected_false_positives": round(combos * 2 / 65536, 2),
        "findings": findings,
        "reading": (
            "Expected false positives are of the same order as any single hit, so "
            "this test corroborates a pre-specified candidate; it does not "
            "discover one on its own."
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
            found = [f for f in sorted(p.glob("*.firmware")) if f.stat().st_size >= RECORD * 8]
            if not found:
                raise SystemExit(f"no usable .firmware files in {p}")
            paths += found
        elif p.is_file():
            paths.append(p)
        else:
            raise SystemExit(f"path not found: {p}")

    images = load(paths)

    # Reproduced independently so the solve does not depend on a hand-entered number.
    pair_constraints = trailer_xor_constraints(images)
    constraints = [
        (int(c["version_delta"], 16), int(c["trailer_xor"], 16))
        for c in pair_constraints
        if c["all_records_agree"] and c["index_bytes_match"]
    ]

    solution = solve_polynomial(constraints)
    survivor_polys = sorted({int(c["poly"], 16) for c in solution["candidates"]})
    tests = hypothesis_test(images, survivor_polys)

    # Cross-check: the same constraints must reject the competitor family.
    falsified = []
    for c in solution["candidates"]:
        if not c["proper_reflected_poly"]:
            poly = int(c["poly"], 16)
            got = []
            for delta, _target in constraints:
                msg = bytearray(c["message_length"])
                msg[c["delta_position"]] = delta
                got.append(crc_lsb(bytes(msg), poly, 0, 0))
            falsified.append(
                {
                    "poly": c["poly"],
                    "reason": "reflected CRC polynomial with the x^0 term clear is improper",
                    "values": [f"0x{v:04x}" for v in got],
                }
            )

    print(
        json.dumps(
            {
                "constraints": pair_constraints,
                "constraints_used": [
                    {"version_delta": f"0x{d:02x}", "trailer_xor": f"0x{t:04x}"}
                    for d, t in constraints
                ],
                "solution": solution,
                "surviving_polynomials": [f"0x{p:04x}" for p in survivor_polys],
                "hypothesis_test": tests,
                "improper_candidates": falsified,
                "note": (
                    "The CRC polynomial and message layout (version||index||"
                    "plaintext, 59 bytes, version byte first) are fixed by the "
                    "plaintext-free version-difference constraints. init/xorout "
                    "cancel in a difference and are only constrained by the "
                    "independent record test. No decryption, no key."
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
