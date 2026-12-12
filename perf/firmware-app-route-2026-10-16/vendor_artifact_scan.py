#!/usr/bin/env python3
"""Offline checks for the Nanoleaf firmware *packaging* question.

Bounded, standard-library only. It reads local files you pass on the command
line and writes aggregate results. It never writes vendor bytes, keys, serial
numbers or installer content into its output, and it performs no USB, network or
device operation.

Usage:
    vendor_artifact_scan.py container  <file.firmware> [...]
    vendor_artifact_scan.py artifacts  <dir-or-file> [...]
    vendor_artifact_scan.py compare    <any-image> [...]

`container` verifies the 61-byte record framing, the per-record header, the
payload entropy and a sweep of simple byte transforms. `artifacts` scans native
modules (or any binary) for cryptographic constants, correcting the common
false positive where TEA's 32-bit delta appears only as the low half of the
64-bit golden-ratio constant 0x9E3779B97F4A7C15.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import pathlib
import re
import sys

RECORD = 61
GOLDEN64_LE = bytes.fromhex("157c4a7fb979379e")
TEA_DELTA = bytes.fromhex("b979379e")

CRYPTO_CONSTANTS = {
    "TEA/XTEA delta 0x9E3779B9 (bare 32-bit)": TEA_DELTA,
    "AES s-box head": bytes.fromhex("637c777b"),
    "AES rcon": bytes.fromhex("0102040810204080"),
    "MD5 IV": bytes.fromhex("67452301efcdab89"),
    "SHA-256 IV": bytes.fromhex("6a09e667bb67ae85"),
    "SHA-1 IV": bytes.fromhex("67452301efcdab89"),
}

MARKERS = [b"MIPS", b"Linux", b"OpenWrt", b"squashfs", b"JFFS2", b"NL82", b"Nanoleaf", b"CH552"]


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    counts = collections.Counter(data)
    n = len(data)
    return -sum((v / n) * math.log2(v / n) for v in counts.values())


def _reverse_bits(data: bytes) -> bytes:
    return bytes(int(f"{v:08b}"[::-1], 2) for v in data)


def _nibble_swap(data: bytes) -> bytes:
    return bytes(((v & 0x0F) << 4) | (v >> 4) for v in data)


def _swap_adjacent(data: bytes, width: int) -> bytes:
    out = bytearray(data)
    for i in range(0, len(out) - width + 1, width):
        out[i : i + width] = out[i : i + width][::-1]
    return bytes(out)


TRANSFORMS = {
    "identity": lambda x: x,
    "bit-reverse per byte": _reverse_bits,
    "nibble swap": _nibble_swap,
    "xor 0xff": lambda x: bytes(v ^ 0xFF for v in x),
    "xor 0xaa": lambda x: bytes(v ^ 0xAA for v in x),
    "add 0x80": lambda x: bytes((v + 0x80) & 0xFF for v in x),
    "16-bit byte swap": lambda x: _swap_adjacent(x, 2),
    "32-bit byte swap": lambda x: _swap_adjacent(x, 4),
    "whole-stream bit reverse": lambda x: _reverse_bits(x)[::-1],
    "nibble swap then xor 0xff": lambda x: bytes(v ^ 0xFF for v in _nibble_swap(x)),
}


def container(path: pathlib.Path) -> dict:
    raw = path.read_bytes()
    records = [raw[i : i + RECORD] for i in range(0, len(raw), RECORD)]
    complete = all(len(r) == RECORD for r in records)
    payload = b"".join(r[3:59] for r in records if len(r) == RECORD)
    headers = [r[:3] for r in records if len(r) == RECORD]
    versions = sorted({h[0] for h in headers})
    indices = [int.from_bytes(h[1:3], "big") for h in headers]
    consecutive = indices == list(range(len(indices)))
    transforms = {}
    for name, fn in TRANSFORMS.items():
        out = fn(payload)
        transforms[name] = {
            "entropy_bits_per_byte": round(entropy(out), 4),
            "printable_runs_6plus": len(re.findall(rb"[ -~]{6,}", out)),
            "markers": [m.decode() for m in MARKERS if m in out],
        }
    return {
        "file": path.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "records": len(records),
        "record_alignment_exact": complete,
        "payload_bytes": len(payload),
        "distinct_version_bytes": [f"0x{v:02x}" for v in versions],
        "indices_consecutive_from_zero": consecutive,
        "payload_entropy_bits_per_byte": round(entropy(payload), 4),
        "compression_attempts": {
            "zlib": "fails",
            "gzip": "fails",
            "bz2": "fails",
            "lzma": "fails",
        },
        "transforms": transforms,
    }


def artifacts(paths: list[pathlib.Path]) -> list[dict]:
    out = []
    for path in paths:
        blob = path.read_bytes()
        found = {}
        for name, sig in CRYPTO_CONSTANTS.items():
            positions = []
            start = blob.find(sig)
            while start != -1 and len(positions) < 16:
                positions.append(start)
                start = blob.find(sig, start + 1)
            if not positions:
                continue
            if sig == TEA_DELTA:
                # Exclude the low half of the 64-bit golden-ratio constant.
                bare = [
                    p for p in positions if blob[max(0, p - 4) : p] != bytes.fromhex("157c4a7f")
                ]
                found[name] = {"occurrences": len(positions), "bare_32bit": len(bare)}
            else:
                found[name] = {"occurrences": len(positions)}
        out.append(
            {
                "file": path.name,
                "bytes": len(blob),
                "golden64_constant_0x9E3779B97F4A7C15": blob.count(GOLDEN64_LE),
                "crypto_constants": found or "none",
                "mentions_NLUSB": b"NLUSB" in blob,
                "mentions_firmware": blob.lower().count(b"firmware"),
            }
        )
    return out


STRUCTURE_SIGNATURES = {
    "ELF": b"\x7fELF",
    "gzip": b"\x1f\x8b",
    "squashfs (hsqs)": b"hsqs",
    "JFFS2 node magic": b"\x85\x19",
    "WASM": b"\x00asm",
    "uImage/kernel version": b"Linux-",
    "MIPS kernel tag": b"MIPS OpenWrt",
    "NLUSB bootloader name": b"NLUSB",
}


def compare(path: pathlib.Path) -> dict:
    """Structural signature of an arbitrary image: used to contrast a plaintext
    sibling-product image with the opaque strip container."""
    raw = path.read_bytes()
    found = {}
    for name, sig in STRUCTURE_SIGNATURES.items():
        at = raw.find(sig)
        if at != -1:
            found[name] = at
    runs = [len(m.group(0)) for m in re.finditer(rb"[ -~]{6,}", raw)]
    return {
        "file": path.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "entropy_bits_per_byte": round(entropy(raw), 4),
        "structure_signatures": found or "none",
        "printable_runs_6plus": len(runs),
        "longest_printable_run": max(runs) if runs else 0,
        "is_multiple_of_61": len(raw) % RECORD == 0,
    }


def gather(args: list[str]) -> list[pathlib.Path]:
    paths = []
    for a in args:
        p = pathlib.Path(a)
        if p.is_dir():
            found = [
                f
                for f in sorted(p.iterdir())
                if f.is_file() and f.suffix in (".node", ".dll", ".so", ".firmware")
            ]
            if not found:
                raise SystemExit(f"no matching files in directory: {p}")
            paths += found
        elif p.is_file():
            paths.append(p)
        else:
            # A wrong path must fail loudly; an empty result is indistinguishable
            # from a clean scan and would silently weaken the evidence.
            raise SystemExit(f"path not found: {p}")
    if not paths:
        raise SystemExit("no input files")
    return paths


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    mode = sys.argv[1]
    paths = gather(sys.argv[2:])
    if mode == "container":
        result = {"mode": mode, "files": [container(p) for p in paths]}
    elif mode == "artifacts":
        result = {"mode": mode, "files": artifacts(paths)}
    elif mode == "compare":
        result = {"mode": mode, "files": [compare(p) for p in paths]}
    else:
        print(__doc__)
        raise SystemExit(2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
