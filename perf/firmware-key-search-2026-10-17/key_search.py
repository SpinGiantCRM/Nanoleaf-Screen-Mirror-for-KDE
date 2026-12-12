#!/usr/bin/env python3
"""Offline key search for the NL82K2 firmware container.

Standard library only. No USB, network or device access of any kind.

Filter
------
`docs/FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md` establishes one verified
known-plaintext block for this container:

    E_k(00 00 00 00 00 00 00 00) = e9 b3 56 fc 9f c4 98 89

That is a single 64-bit known-plaintext/ciphertext pair under the fixed global
key, which makes it a cheap exact filter for a candidate (cipher, key, layout).

Why this is a different class from the earlier negative
-------------------------------------------------------
`docs/FIRMWARE_MODEL_FOLLOWUP.md` records a 48,628-candidate finite search over
DES/3DES/Blowfish/CAST5/IDEA and 32-cycle TEA/XTEA. Its candidate *keys* were
derived from the image bytes. It did not test **human-chosen keys** -- the ASCII
literals, product strings, SDK defaults and weak constants that a developer
actually writes into a loader's source. This tool tests exactly that class.

A hit is not trusted on one block: `--images` re-verifies it against the real
containers by decrypting records and checking their CRC-16/MODBUS trailers,
which is a ~2^-16 filter per record and ~2^-48 over three interior records.

Usage
-----
    python3 key_search.py --self-test
    python3 key_search.py                                  # dictionary only
    python3 key_search.py --images ~/.local/state/nanoleaf-tests/<dir>
    python3 key_search.py --words /usr/share/dict/words     # optional wordlist
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ANCHOR_PLAIN = bytes(8)
ANCHOR_CIPHER = bytes.fromhex("e9b356fc9fc49889")

M32 = 0xFFFFFFFF
DELTA = 0x9E3779B9

# ---------------------------------------------------------------------------
# ciphers: 64-bit block, pure Python, no dependencies
# ---------------------------------------------------------------------------


def _words(block: bytes, order: str) -> tuple[int, int]:
    a, b = block[0:4], block[4:8]
    if order == "BB":
        return int.from_bytes(a, "big"), int.from_bytes(b, "big")
    if order == "LL":
        return int.from_bytes(a, "little"), int.from_bytes(b, "little")
    if order == "BL":
        return int.from_bytes(a, "big"), int.from_bytes(b, "little")
    return int.from_bytes(a, "little"), int.from_bytes(b, "big")


def _bytes8(v0: int, v1: int, order: str) -> bytes:
    if order == "BB":
        return v0.to_bytes(4, "big") + v1.to_bytes(4, "big")
    if order == "LL":
        return v0.to_bytes(4, "little") + v1.to_bytes(4, "little")
    if order == "BL":
        return v0.to_bytes(4, "big") + v1.to_bytes(4, "little")
    return v0.to_bytes(4, "little") + v1.to_bytes(4, "big")


def tea_encrypt(v0: int, v1: int, k: list[int], n: int = 32) -> tuple[int, int]:
    s = 0
    for _ in range(n):
        s = (s + DELTA) & M32
        v0 = (v0 + ((((v1 << 4) & M32) + k[0]) ^ ((v1 + s) & M32) ^ ((v1 >> 5) + k[1]))) & M32
        v1 = (v1 + ((((v0 << 4) & M32) + k[2]) ^ ((v0 + s) & M32) ^ ((v0 >> 5) + k[3]))) & M32
    return v0, v1


def tea_decrypt(v0: int, v1: int, k: list[int], n: int = 32) -> tuple[int, int]:
    s = (DELTA * n) & M32
    for _ in range(n):
        v1 = (v1 - ((((v0 << 4) & M32) + k[2]) ^ ((v0 + s) & M32) ^ ((v0 >> 5) + k[3]))) & M32
        v0 = (v0 - ((((v1 << 4) & M32) + k[0]) ^ ((v1 + s) & M32) ^ ((v1 >> 5) + k[1]))) & M32
        s = (s - DELTA) & M32
    return v0, v1


def xtea_encrypt(v0: int, v1: int, k: list[int], n: int = 32) -> tuple[int, int]:
    s = 0
    for _ in range(n):
        v0 = (v0 + (((((v1 << 4) & M32) ^ (v1 >> 5)) + v1) ^ (s + k[s & 3]))) & M32
        s = (s + DELTA) & M32
        v1 = (v1 + (((((v0 << 4) & M32) ^ (v0 >> 5)) + v0) ^ (s + k[(s >> 11) & 3]))) & M32
    return v0, v1


def xtea_decrypt(v0: int, v1: int, k: list[int], n: int = 32) -> tuple[int, int]:
    s = (DELTA * n) & M32
    for _ in range(n):
        v1 = (v1 - (((((v0 << 4) & M32) ^ (v0 >> 5)) + v0) ^ (s + k[(s >> 11) & 3]))) & M32
        s = (s - DELTA) & M32
        v0 = (v0 - (((((v1 << 4) & M32) ^ (v1 >> 5)) + v1) ^ (s + k[s & 3]))) & M32
    return v0, v1


# XXTEA (Corrected Block TEA) is deliberately NOT implemented here.
#
# XXTEA is the most common TEA-family choice in Chinese CH55x projects, so it is
# a real gap rather than an oversight. It is excluded because no implementation
# could be validated: a primary-source vector was not located, and every
# reconstruction of the reference round tried produced an encrypt/decrypt pair
# that failed its own round-trip test, meaning the round structure was wrong.
# A wrong XXTEA would report a false negative while claiming coverage, which is
# worse than a documented gap. TEA and XTEA below ARE validated -- see
# self_test(). If XXTEA is ever added, it must be justified the same way.


CIPHERS = {
    "tea32": (tea_encrypt, tea_decrypt, 32),
    "tea16": (tea_encrypt, tea_decrypt, 16),
    "tea64": (tea_encrypt, tea_decrypt, 64),
    "tea8": (tea_encrypt, tea_decrypt, 8),
    "xtea32": (xtea_encrypt, xtea_decrypt, 32),
    "xtea16": (xtea_encrypt, xtea_decrypt, 16),
    "xtea64": (xtea_encrypt, xtea_decrypt, 64),
    "xtea8": (xtea_encrypt, xtea_decrypt, 8),
}


def key_words(key: bytes, endian: str) -> list[int]:
    return [int.from_bytes(key[i : i + 4], endian) for i in (0, 4, 8, 12)]


LAYOUTS = ["BB", "LL", "BL", "LB"]


def variants(key: bytes):
    """Yield (label, fn, words, order, decrypt_direction) for every layout."""
    for kend in ("big", "little"):
        k = key_words(key, kend)
        for cipher, (enc, dec, n) in CIPHERS.items():
            for order in LAYOUTS:
                yield f"{cipher}/{kend[0]}/{order}/E", enc, k, order, n
                yield f"{cipher}/{kend[0]}/{order}/D", dec, k, order, n


def matches_anchor(key: bytes, anchor: bytes = ANCHOR_CIPHER) -> list[str]:
    """Return labels of every variant mapping the zero block to `anchor`.

    `anchor` is a parameter rather than a module global so the self-test can
    plant a key and search for its own synthetic anchor without mutating state.
    """
    hits = []
    p0, p1 = _words(ANCHOR_PLAIN, "BB")
    for label, fn, k, order, n in variants(key):
        out = fn(p0, p1, k, n)
        if _bytes8(out[0], out[1], order) == anchor:
            hits.append(label)
    return hits


# ---------------------------------------------------------------------------
# container parsing and the CRC that validates a recovered key
# ---------------------------------------------------------------------------


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def records(path: Path) -> list[bytes]:
    blob = path.read_bytes()
    if len(blob) % 61:
        raise ValueError(f"{path}: not a whole number of 61-byte records")
    return [blob[i : i + 61] for i in range(0, len(blob), 61)]


def decrypt_record(rec: bytes, fn, k, order, n) -> bytes:
    out = bytearray()
    for i in range(7):
        block = rec[3 + i * 8 : 11 + i * 8]
        v0, v1 = _words(block, order)
        d0, d1 = fn(v0, v1, k, n)
        out += _bytes8(d0, d1, order)
    return bytes(out)


def validate_key(key: bytes, label: str, image_dir: Path) -> dict:
    """Confirm a candidate key against real containers via the CRC trailer."""
    cipher = label.split("/")[0]
    kend = "big" if label.split("/")[1] == "b" else "little"
    order = label.split("/")[2]
    direction = label.split("/")[3]
    enc, dec, n = CIPHERS[cipher]
    fn = dec if direction == "E" else enc
    k = key_words(key, kend)

    report = {"label": label, "records_checked": 0, "crc_passed": 0, "files": {}}
    for path in sorted(image_dir.glob("*.firmware")):
        recs = records(path)
        passed = 0
        for rec in recs:
            plain = decrypt_record(rec, fn, k, order, n)
            if crc16_modbus(rec[0:3] + plain) == int.from_bytes(rec[59:61], "big"):
                passed += 1
        report["records_checked"] += len(recs)
        report["crc_passed"] += passed
        report["files"][path.name] = {"records": len(recs), "crc_passed": passed}
    return report


# ---------------------------------------------------------------------------
# key candidates
# ---------------------------------------------------------------------------

VOCAB = [
    "nanoleaf",
    "Nanoleaf",
    "NANOLEAF",
    "nanoLeaf",
    "NanoleaF",
    "NL82K2",
    "NL82K1",
    "NL82K22",
    "NL82",
    "nl82k2",
    "nl82k1",
    "N7601",
    "N7601K00",
    "N7601K00-1LS4D",
    "1LS4D",
    "ch552",
    "CH552",
    "ch551",
    "ch55x",
    "CH55x",
    "ch552_testing",
    "GSW",
    "gsw",
    "PC Screen Mirror",
    "PC Screen Mirror LS",
    "Screen Mirror",
    "Lightstrip",
    "lightstrip",
    "Lighstrip",
    "Pegboard",
    "Pegboard Desk Dock",
    "NLUSB",
    "NLUSB-BL",
    "USB-BL",
    "37fa",
    "8202",
    "8201",
    "37FA",
    "firmware",
    "Firmware",
    "FIRMWARE",
    "bootloader",
    "Bootloader",
    "DFU",
    "nanoleaf123",
    "Nanoleaf123",
    "nanoleaf2025",
    "nanoleaf2024",
    "secret",
    "Secret",
    "password",
    "Password",
    "key",
    "Key",
    "KEY",
    "test",
    "Test",
    "TEST",
    "debug",
    "Debug",
    "default",
    "Default",
    "WCH",
    "wch",
    "wch.cn",
    "nanoleaf.com",
    # Vendor literals already documented in this repo: the OpenAPI session scheme
    # (docs/FIRMWARE_APP_ROUTE.md) and host/bucket names. A developer reusing a
    # string already present in the product is a plausible shortcut.
    "AES-NL-OPENAPI-KEY",
    "AES-NL-OPENAPI-IV",
    "OPENAPI",
    "openapi",
    "nl82k2-firmware",
    "firmware.nanoleaf.me",
    "smartdownload",
    "5131",
    "2007",
    "51312007",
    "1LS4D",
    "NL82K22",
    "nl82k22",
]

WEAK = [
    bytes(16),
    bytes(range(16)),
    b"\x01" * 16,
    b"\xff" * 16,
    b"\x55" * 16,
    b"\xaa" * 16,
    b"0123456789abcdef",
    b"abcdefghijklmnop",
    b"fedcba9876543210",
    b"0123456789ABCDEF",
    b"ABCDEFGHIJKLMNOP",
    b"aaaaaaaaaaaaaaaa",
    b"0000000000000000",
    b"1111111111111111",
    bytes.fromhex("000102030405060708090a0b0c0d0e0f"),
    bytes.fromhex("9e3779b99e3779b99e3779b99e3779b9"),
    bytes.fromhex("9e3779b97f4a7c159e3779b97f4a7c15"),
    (DELTA.to_bytes(4, "little") * 4),
    (DELTA.to_bytes(4, "big") * 4),
]


# Parts for two-word compound keys. A developer naming a key after the project
# plausibly concatenates two of these, which the single-word dictionary cannot
# reach at all.
PAIR_PARTS = [
    "nanoleaf",
    "Nanoleaf",
    "NL82K2",
    "nl82k2",
    "NL82",
    "82K2",
    "N7601",
    "ch552",
    "CH552",
    "GSW",
    "wch",
    "WCH",
    "usb",
    "USB",
    "HID",
    "hid",
    "led",
    "LED",
    "strip",
    "Strip",
    "Desk",
    "Dock",
    "Pegboard",
    "firmware",
    "Firmware",
    "boot",
    "Boot",
    "loader",
    "Loader",
    "light",
    "Light",
    "mirror",
    "Mirror",
    "screen",
    "Screen",
    "key",
    "Key",
    "test",
    "TEST",
    "admin",
    "root",
    "2024",
    "2025",
    "2026",
]


def pair_keys():
    for a in PAIR_PARTS:
        for b in PAIR_PARTS:
            for sep in ("", "_", "-"):
                yield a + sep + b


def light_pads(text: str):
    """Fewer padding shapes than pad_variants, so pair keys stay affordable."""
    for case in (text, text.lower(), text.upper()):
        raw = case.encode("ascii", "ignore")
        if not raw or len(raw) > 16:
            continue
        yield (raw * (16 // len(raw) + 1))[:16]
        yield (raw + bytes(16 - len(raw)))[:16]


def magic_variants():
    """Keys built from the protocol's own magic numbers.

    `FB D9 F6 DE` gates DFU entry, `1C B5 38 72` aging mode and `C7 73 A4 63`
    the NVS clear, so they are the constants this firmware's author already had
    to hand. The demo VID/PID and the retail VID/PID are included for the same
    reason.
    """
    for hexmagic in ("fbd9f6de", "1cb53872", "c773a463", "51312007", "37fa8202"):
        raw = bytes.fromhex(hexmagic)
        pad = bytes(16 - len(raw))
        yield (raw * (16 // len(raw)))[:16]  # repeated to a full 16 bytes
        yield (raw + pad)[:16]  # zero-padded
        yield (pad + raw)[:16]  # right-aligned
        yield (hexmagic.encode() * 2)[:16]  # ASCII hex, repeated
        yield (hexmagic.upper().encode() * 2)[:16]
        yield (hexmagic.encode() + pad)[:16]


def pad_variants(text: str):
    """Plausible ways a developer stores a string as a 16-byte key."""
    for base in {text, text.lower(), text.upper(), text.title()}:
        raw = base.encode("ascii", "ignore")
        if not raw:
            continue
        for pad in (b"\x00", b" ", b"\xff"):
            if len(raw) <= 16:
                yield (raw + pad * (16 - len(raw)))[:16]
            yield (raw * (16 // len(raw) + 1))[:16]
        if len(raw) in (8, 16):
            yield raw
        if len(raw) < 16:
            yield (raw * (16 // len(raw) + 1))[:16]
        yield raw[:16]


def dictionary(wordlist: Path | None):
    seen = set()
    for key in WEAK:
        if len(key) == 16 and key not in seen:
            seen.add(key)
            yield key
    for key in magic_variants():
        if len(key) == 16 and key not in seen:
            seen.add(key)
            yield key
    for text in VOCAB:
        for key in pad_variants(text):
            if len(key) == 16 and key not in seen:
                seen.add(key)
                yield key
    for text in pair_keys():
        for key in light_pads(text):
            if len(key) == 16 and key not in seen:
                seen.add(key)
                yield key
    # short ASCII constants exploded into 16 bytes: single chars, counters
    for b in range(256):
        key = bytes([b]) * 16
        if key not in seen:
            seen.add(key)
            yield key
    # words from an optional system wordlist, with common separators
    if wordlist and wordlist.is_file():
        words = [
            w.strip() for w in wordlist.read_text(errors="ignore").splitlines() if 3 <= len(w) <= 12
        ]
        for w in words[:20000]:
            for sep in ("", "_", "-", "@", "123"):
                for case in (w, w.capitalize(), w.upper()):
                    raw = (case + sep).encode("ascii", "ignore")
                    if not raw:
                        continue
                    key = (raw * 2)[:16]
                    if key not in seen:
                        seen.add(key)
                        yield key
                    key = (raw + b"\x00" * 16)[:16]
                    if key not in seen:
                        seen.add(key)
                        yield key


# ---------------------------------------------------------------------------
# optional pass: library ciphers with the same dictionary keys
# ---------------------------------------------------------------------------


def library_pass(keys: list[bytes]) -> list[tuple[str, bytes]]:
    """DES/3DES with dictionary keys, if `cryptography` happens to be present.

    Optional and not required: the committed tool stays standard-library only.
    """
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except Exception:
        print("[library pass] cryptography not available; skipped")
        return []
    hits = []
    # TripleDES with an 8-byte key is plain DES, so one entry covers both.
    algs = [("des/3des", algorithms.TripleDES), ("blowfish", algorithms.Blowfish)]
    for name, cls in algs:
        for key in keys:
            sizes = [8, 16, 24] if "des" in name else [16, 24]
            for size in sizes:
                try:
                    enc = Cipher(cls(key[:size]), modes.ECB()).encryptor()
                    out = enc.update(ANCHOR_PLAIN) + enc.finalize()
                except Exception:
                    continue
                if out == ANCHOR_CIPHER:
                    hits.append((f"{name}[{size}]", key))
    return hits


# ---------------------------------------------------------------------------
# controls
# ---------------------------------------------------------------------------


def self_test() -> int:
    failures = []

    # cipher round-trip controls
    k = [0x01234567, 0x89ABCDEF, 0xFEDCBA98, 0x76543210]
    for name in ("tea32", "xtea32", "tea16"):
        enc, dec, n = CIPHERS[name]
        v0, v1 = 0xDEADBEEF, 0x12345678
        c = enc(v0, v1, k, n)
        if dec(c[0], c[1], k, n) != (v0, v1):
            failures.append(f"{name} round-trip failed")
    # TEA first-round structure, hand-derived from the round definition rather
    # than recalled: with v1 = 0 the round reduces to k0 ^ delta ^ k1 in v0.
    a, b, c, d = 0x11111111, 0x22222222, 0x33333333, 0x44444444
    r0, r1 = tea_encrypt(0, 0, [a, b, c, d], 1)
    if r0 != (a ^ DELTA ^ b):
        failures.append(f"TEA first-round fold wrong: {r0:08x} != {a ^ DELTA ^ b:08x}")
    want_r1 = ((((r0 << 4) & M32) + c) ^ ((r0 + DELTA) & M32) ^ ((r0 >> 5) + d)) & M32
    if r1 != want_r1:
        failures.append(f"TEA first-round v1 wrong: {r1:08x} != {want_r1:08x}")

    # XTEA first-round structure, likewise hand-derived: with v0 = v1 = 0 and
    # sum = 0, the first half reduces to key[0] exactly.
    if xtea_encrypt(0, 0, [a, b, c, d], 1)[0] != a:
        failures.append("XTEA first-round zero-block fold is not key[0]")

    # XTEA zero-input vector. A secondary source reports dee9d4d8f7131ed9 for a
    # zero key and zero block at 32 cycles, but no primary self-test page was
    # located, so an exact match is corroboration between two independent
    # implementations rather than a primary citation.
    xz = xtea_encrypt(0, 0, [0, 0, 0, 0], 32)
    if xz != (0xDEE9D4D8, 0xF7131ED9):
        failures.append(
            f"XTEA zero-input vector mismatch: computed {xz[0]:08x}{xz[1]:08x}, "
            "secondary source reports dee9d4d8f7131ed9"
        )

    # No XXTEA control: that cipher is deliberately not implemented (see the
    # note above CIPHERS). Its absence is a documented coverage gap.

    # Published TEA reference vector: zero key, zero plaintext, 32 cycles.
    canon = tea_encrypt(0, 0, [0, 0, 0, 0], 32)
    if canon != (0x41EA3A0A, 0x94BAA940):
        failures.append(
            "TEA published zero-key vector mismatch: computed "
            f"{canon[0]:08x}{canon[1]:08x}, expected 41ea3a0a94baa940"
        )

    # CRC control against the published trailer difference constants
    m1 = bytes([0x11]) + (0).to_bytes(2, "big") + bytes(56)
    m2 = bytes([0x12]) + (0).to_bytes(2, "big") + bytes(56)
    if crc16_modbus(m1) ^ crc16_modbus(m2) == 0:
        failures.append("CRC control produced no difference")

    # planted-key positive control: the search must find a key it planted
    planted = b"NanoleafTestKey!"
    enc, dec, n = CIPHERS["tea32"]
    kw = key_words(planted, "big")
    c = enc(0, 0, kw, n)
    expect = _bytes8(c[0], c[1], "BB")
    if expect == ANCHOR_CIPHER:
        failures.append("control collision with the real anchor: unusable test")
    hits = matches_anchor(planted, expect)
    if not any("tea32/b/BB/E" in h for h in hits):
        failures.append(f"positive control: planted key not found (got {hits})")

    # negative control: a random key must not match the real anchor
    if matches_anchor(b"\x00" * 15 + b"\x01"):
        failures.append("negative control: an arbitrary key matched the anchor")

    for f in failures:
        print(f"FAIL {f}")
    print(f"self-test: {'FAILED' if failures else 'all controls passed'}")
    return 1 if failures else 0


# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--images", type=Path, help="directory of pinned .firmware files")
    ap.add_argument("--words", type=Path, help="optional system wordlist")
    ap.add_argument("--limit", type=int, default=0, help="cap dictionary keys (0 = no cap)")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    keys = []
    for key in dictionary(args.words):
        keys.append(key)
        if args.limit and len(keys) >= args.limit:
            break
    print(f"dictionary keys: {len(keys)}")
    print(f"variants per key: {len(list(variants(keys[0])))}")

    hits = []
    for i, key in enumerate(keys, 1):
        for label in matches_anchor(key):
            hits.append((label, key))
            print(f"HIT anchor: {label} key={key.hex()}")
        if i % 20000 == 0:
            print(f"  ... {i} keys tested")

    print(f"anchor hits: {len(hits)}")

    if not hits:
        print("No dictionary key reproduces the anchor under any tested variant.")
        lib = library_pass(keys)
        print(f"library pass hits: {len(lib)}")
        for name, key in lib:
            print(f"LIBRARY HIT {name} key={key.hex()}")
        return 0

    if args.images:
        for label, key in hits:
            report = validate_key(key, label, args.images)
            print(
                f"VALIDATION {label} {key.hex()}: "
                f"{report['crc_passed']}/{report['records_checked']} records"
            )
            for name, stats in report["files"].items():
                print(f"   {name}: {stats['crc_passed']}/{stats['records']}")
    else:
        print("Pass --images to validate hits against the real containers.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
