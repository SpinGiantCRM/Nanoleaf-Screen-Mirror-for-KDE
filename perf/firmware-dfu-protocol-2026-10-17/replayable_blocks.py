#!/usr/bin/env python3
"""Are the official update containers directly replayable to the loader?

The vendor's Windows updater slices a downloaded image at 61-byte boundaries and
sends each slice verbatim as the payload of a DFU write command:

    report = 00 71 00 3D <61 bytes>

Nothing is re-encoded, so the stored container is already the loader's own wire
format. That is what makes a reversion route possible *without* any key: the
vendor's own ciphertext can be replayed byte-for-byte.

This tool checks that claim mechanically against the official images. It is
offline and read-only: standard library only, no USB, no network, no device
access, no decryption and no key material.

What it verifies per image:
  * the file is a whole number of 61-byte records;
  * every record carries one firmware version byte, consistent across the file,
    decoded as high nibble major / low nibble minor;
  * the big-endian block number in each record equals its position, so replay
    needs no index rewriting;
  * the record splits into version (1) + block (2) + data (56) + trailer (2);
  * the exact 65-byte write report for a record is reconstructible;
  * the file's SHA-256 matches a pinned official hash when one is known.

It does NOT verify the trailer. The trailer is a CRC-16 over the *decrypted*
data, so checking it would require the controller's key. Trailer validity is
reported as unknown, never as a pass.

The committed output never contains vendor image bytes. Write reports are
reported by length, framing and SHA-256, not in hex.

Self-test:
    python3 replayable_blocks.py --self-test

Against the official images (private copies, not in this repository):
    python3 replayable_blocks.py ~/.local/state/nanoleaf-tests/<dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys

RECORD = 61
DATA_BYTES = 56
VERSION_OFFSET = 0
BLOCK_OFFSET = 1
DATA_OFFSET = 3
TRAILER_OFFSET = 59
WRITE_OPCODE = 0x71
WRITE_LENGTH = 0x3D  # 61, matching the vendor updater's own report framing
REPORT_ID = 0x00
MAX_RECORDS = 4096

# Pinned public hashes of the five official variants, as distributed by the
# vendor and recorded in docs/CLOSED_CASE_FIRMWARE_RESEARCH.md. A mismatch is
# reported, not treated as fatal: a private copy may legitimately differ.
PINNED_SHA256 = {
    "1.1.0.firmware": "1ffcf5900dee6ae70f49623fd1ed047b0d923754bc9a4224a99c193a37b71ffa",
    "1.2.0.firmware": "1a50962b641d9ba8a4c5f5a0c2fb82e55924700b45b030bc020d43e28a5f274c",
    "1.3.0.firmware": "9a5f84be343e57238c95ca7d6acac1ddf6364bd59c39e646df8519c4e9419518",
    "1.4.0.firmware": "de7f11f76c9ad8ac6bb6e2595c89d5ce8da39a9ace7155cc4fd6d5e61c99f3a2",
    "1.5.0.firmware": "05ae98ac932d18fb9bf1579e744401827f9ac068347cdb968426363ec45ef3de",
}


def decode_version(byte: int) -> str:
    """Major nibble . minor nibble, as the vendor specification defines it."""
    return f"{byte >> 4}.{byte & 0x0F}.0"


def write_report(record: bytes) -> bytes:
    """The 65-byte host report the vendor updater sends for one record."""
    payload = bytes([REPORT_ID, WRITE_OPCODE, WRITE_LENGTH >> 8, WRITE_LENGTH & 0xFF])
    return payload + record


def check_container(name: str, blob: bytes) -> dict:
    """Structural and replay-shape checks for one container image."""
    result: dict = {"name": name, "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
    result["hash_pinned"] = PINNED_SHA256.get(name) == result["sha256"]

    if len(blob) == 0:
        result["error"] = "empty file"
        return result
    if len(blob) % RECORD != 0:
        result["error"] = f"size {len(blob)} is not a multiple of {RECORD}"
        return result

    count = len(blob) // RECORD
    result["records"] = count
    if count > MAX_RECORDS:
        result["error"] = f"{count} records exceeds the {MAX_RECORDS} limit"
        return result

    versions: set[int] = set()
    bad_block_numbers: list[int] = []
    report_sha = ""
    for index in range(count):
        record = blob[index * RECORD : (index + 1) * RECORD]
        versions.add(record[VERSION_OFFSET])
        block = int.from_bytes(record[BLOCK_OFFSET : BLOCK_OFFSET + 2], "big")
        if block != index:
            bad_block_numbers.append(index)
        if index == 0:
            report_sha = hashlib.sha256(write_report(record)).hexdigest()

    result["version_bytes"] = sorted(versions)
    result["versions"] = sorted(decode_version(v) for v in versions)
    result["single_version"] = len(versions) == 1
    result["block_numbers_consecutive_from_zero"] = not bad_block_numbers
    result["first_mismatching_block"] = bad_block_numbers[0] if bad_block_numbers else None

    result["layout"] = {
        "version_bytes": 1,
        "block_number_bytes": 2,
        "data_bytes": DATA_BYTES,
        "trailer_bytes": RECORD - TRAILER_OFFSET,
        "trailer_verified": False,
        "trailer_note": "CRC-16 covers decrypted data; unverifiable without the key",
    }
    result["restore_write_reports"] = count
    result["total_data_bytes_written"] = count * DATA_BYTES
    result["first_write_report_bytes"] = len(write_report(b"\x00" * RECORD))
    result["first_write_report_sha256"] = report_sha
    result["restore_framing"] = "00 71 00 3D <61 bytes>"
    result["flat_ms_precheck"] = (
        result["single_version"] and result["block_numbers_consecutive_from_zero"] and count > 0
    )
    return result


def load(paths: list[str]) -> list[tuple[str, bytes]]:
    """Resolve directories to their .firmware files and read them bounded."""
    files: list[pathlib.Path] = []
    for raw in paths:
        path = pathlib.Path(raw)
        if path.is_dir():
            files.extend(sorted(path.glob("*.firmware")))
        elif path.is_file():
            files.append(path)
        else:
            raise SystemExit(f"path does not exist: {path}")
    if not files:
        raise SystemExit("no .firmware files matched")
    out: list[tuple[str, bytes]] = []
    for path in files:
        size = path.stat().st_size
        if size > RECORD * MAX_RECORDS:
            raise SystemExit(f"{path} is larger than the bounded limit")
        out.append((path.name, path.read_bytes()))
    return out


def self_test() -> int:
    """Generated positive and corruption controls. Returns an exit status."""
    failures: list[str] = []

    def generated(count: int, version: int, break_at: int | None = None) -> bytes:
        chunks = []
        for index in range(count):
            data = bytes((index * 7 + offset * 31) % 251 for offset in range(DATA_BYTES))
            record = bytearray(bytes([version]) + index.to_bytes(2, "big") + data + b"\x00\x00")
            if break_at is not None and index == break_at:
                record[BLOCK_OFFSET] = 0xFF
            chunks.append(bytes(record))
        return b"".join(chunks)

    good = check_container("1.5.0.firmware", generated(12, 0x15))
    if not good.get("flat_ms_precheck"):
        failures.append("a well-formed generated image was rejected")
    if good.get("versions") != ["1.5.0"]:
        failures.append("the version nibbles were decoded incorrectly")
    if good.get("restore_write_reports") != 12:
        failures.append("the write-report count was wrong")
    if good.get("first_write_report_bytes") != 65:
        failures.append("the first write report was not 65 bytes")
    if len(good.get("first_write_report_sha256", "")) != 64:
        failures.append("the first write report hash was missing")

    empty = check_container("empty.firmware", b"")
    if "error" not in empty:
        failures.append("an empty image was not rejected")

    ragged = check_container("ragged.firmware", generated(4, 0x15) + b"\x00")
    if "error" not in ragged:
        failures.append("a non-record-aligned image was not rejected")

    renumbered = check_container("renumbered.firmware", generated(8, 0x15, break_at=3))
    if renumbered.get("flat_ms_precheck"):
        failures.append("a wrong block number was not detected")
    if renumbered.get("first_mismatching_block") != 3:
        failures.append("the first mismatching block was misreported")

    mixed = check_container("mixed.firmware", generated(3, 0x15) + generated(3, 0x14))
    if mixed.get("single_version"):
        failures.append("a mixed-version image was not detected")

    oversize = check_container("oversize.firmware", b"\x00" * (RECORD * (MAX_RECORDS + 1)))
    if "error" not in oversize:
        failures.append("an oversize image was not rejected")

    print(
        json.dumps(
            {
                "self_test": "pass" if not failures else "fail",
                "controls": 7,
                "failures": failures,
            },
            indent=2,
        )
    )
    return 0 if not failures else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="container files or directories")
    parser.add_argument("--self-test", action="store_true", help="run generated controls")
    args = parser.parse_args()

    if args.self_test:
        return self_test()
    if not args.paths:
        parser.error("supply at least one path, or --self-test")

    images = [check_container(name, blob) for name, blob in load(args.paths)]
    print(json.dumps({"images": images}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
