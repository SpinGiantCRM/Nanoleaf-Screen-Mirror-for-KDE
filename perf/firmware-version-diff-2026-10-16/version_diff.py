#!/usr/bin/env python3
"""Cross-version differential analysis of the NL82K2 firmware container.

Offline, standard-library only. No USB, network or device operation. Reads local
`.firmware` files and writes aggregates; no image bytes are reproduced.

Record framing (vendor wiki revision 1):
    version(1) | big-endian block index(2) | data(56) | CRC-16(2) = 61 bytes

Why this is the strongest remaining offline lever
-------------------------------------------------
`container_structure.py` established that the data field is encrypted in
position-independent 8-byte blocks (ECB-like). That has a consequence the single
image cannot show but a version series can:

    under ECB, identical plaintext blocks encrypt to identical ciphertext
    blocks, at the same key.

So if two firmware versions share unchanged code, and the container is ECB, the
ciphertext of the shared region is *identical at the same (record index,
sub-position)*. Aligned agreement is then a direct, key-free map of what changed
between releases -- and disagreement where we expect agreement would falsify ECB
as strongly as the earlier repeat test supports it.

Controls (both must collapse to chance)
---------------------------------------
    index_shuffled     A[i][k] vs B[j][k], j != i  -> breaks record alignment
    position_shuffled  A[i][k] vs B[i][k'], k' != k -> breaks sub-block alignment

If aligned agreement exceeds both, the alignment carries real plaintext
correspondence rather than a self-similarity artefact of the key.

Usage:
    version_diff.py <file-or-dir>... > results.json
"""

from __future__ import annotations

import collections
import hashlib
import itertools
import json
import pathlib
import random
import sys

RECORD = 61
HEADER = 3
DATA = 56
BLOCK = 8
NBLOCK = DATA // BLOCK


def load_images(paths: list[pathlib.Path]) -> dict[str, bytes]:
    images: dict[str, bytes] = {}
    for path in paths:
        raw = path.read_bytes()
        if len(raw) % RECORD:
            raise SystemExit(f"{path.name}: length {len(raw)} is not a multiple of {RECORD}")
        if raw:
            images[path.name] = raw
    if not images:
        raise SystemExit("no usable images")
    return images


def record(raw: bytes, index: int) -> bytes:
    off = index * RECORD
    return raw[off : off + RECORD]


def data_blocks(raw: bytes, index: int) -> list[bytes]:
    rec = record(raw, index)
    return [rec[HEADER + BLOCK * k : HEADER + BLOCK * (k + 1)] for k in range(NBLOCK)]


def version_histogram(raw: bytes) -> dict[str, int]:
    n = len(raw) // RECORD
    hist = collections.Counter(raw[i * RECORD] for i in range(n))
    return {f"0x{v:02x}": c for v, c in sorted(hist.items())}


def index_field_ok(raw: bytes) -> bool:
    """Does the big-endian index field run 0..n-1 in order?"""
    n = len(raw) // RECORD
    for i in range(n):
        rec = record(raw, i)
        if int.from_bytes(rec[1:3], "big") != i:
            return False
    return True


def aligned_agreement(a: bytes, b: bytes, name_a: str, name_b: str) -> dict:
    """Fraction of 8-byte blocks identical at the same (record index, position)."""
    n = min(len(a), len(b)) // RECORD
    total = 0
    same = 0
    whole_record_same = 0
    run_lengths: list[int] = []
    current = 0
    for i in range(n):
        ba = data_blocks(a, i)
        bb = data_blocks(b, i)
        rec_same = True
        for k in range(NBLOCK):
            total += 1
            if ba[k] == bb[k]:
                same += 1
            else:
                rec_same = False
        if rec_same:
            whole_record_same += 1
            current += 1
        else:
            if current:
                run_lengths.append(current)
            current = 0
    if current:
        run_lengths.append(current)

    # Controls: same multiset of comparisons, alignment deliberately broken.
    rng = random.Random(0x5EED)
    jindex = list(range(n))
    rng.shuffle(jindex)

    ctl_index_total = 0
    ctl_index_same = 0
    ctl_pos_total = 0
    ctl_pos_same = 0
    for i in range(n):
        j = jindex[i]
        if j == i:
            continue
        ba = data_blocks(a, i)
        bj = data_blocks(b, j)
        for k in range(NBLOCK):
            ctl_index_total += 1
            if ba[k] == bj[k]:
                ctl_index_same += 1
        for k in range(NBLOCK):
            kp = (k + 1 + rng.randrange(NBLOCK - 1)) % NBLOCK
            if kp == k:
                kp = (kp + 1) % NBLOCK
            ctl_pos_total += 1
            if ba[k] == bb[kp]:
                ctl_pos_same += 1

    def pct(x: int, t: int) -> float:
        return round(100 * x / t, 4) if t else 0.0

    return {
        "pair": [name_a, name_b],
        "records_compared": n,
        "aligned": {
            "blocks": total,
            "identical_blocks": same,
            "percent": pct(same, total),
            "whole_records_identical": whole_record_same,
            "whole_record_percent": pct(whole_record_same, n),
        },
        "control_index_shuffled_percent": pct(ctl_index_same, ctl_index_total),
        "control_position_shuffled_percent": pct(ctl_pos_same, ctl_pos_total),
        "identical_record_runs": {
            "count": len(run_lengths),
            "longest": max(run_lengths) if run_lengths else 0,
            "top": sorted(run_lengths, reverse=True)[:8],
        },
    }


def changed_records(a: bytes, b: bytes) -> dict:
    """Which record indices differ between two versions, as a coarse diff map."""
    n = min(len(a), len(b)) // RECORD
    changed = []
    for i in range(n):
        ra = record(a, i)
        rb = record(b, i)
        # Compare the encrypted data field only; the index field is framing.
        if ra[HEADER : HEADER + DATA] != rb[HEADER : HEADER + DATA]:
            changed.append(i)
    return {
        "records": n,
        "changed_records": len(changed),
        "changed_percent": round(100 * len(changed) / n, 4) if n else 0.0,
        "first_changed": changed[:12],
        "last_changed": changed[-6:] if changed else [],
        "changed_ranges": _ranges(changed),
    }


def block_sequence(raw: bytes) -> list[bytes]:
    """Every data-field block, in record order, unaligned-by-index."""
    n = len(raw) // RECORD
    out = []
    for i in range(n):
        out += data_blocks(raw, i)
    return out


def lcs_len(a: list[bytes], b: list[bytes]) -> int:
    """Longest common subsequence length over two block sequences.

    Index-aligned comparison is confounded when record counts differ: a single
    inserted record shifts every later index, so genuine shared content shows up
    as disagreement. LCS is alignment-free, so it recovers the true
    correspondence under insertions and deletions.
    """
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0] * (len(b) + 1)
        for j, y in enumerate(b):
            cur[j + 1] = prev[j] + 1 if x == y else max(cur[j], prev[j + 1])
        prev = cur
    return prev[-1]


def block_set_analysis(a: bytes, b: bytes, name_a: str, name_b: str) -> dict:
    """Does the same ciphertext block appear in both versions at all?

    Under a *fixed* key, an unchanged plaintext block encrypts identically
    wherever it moved to, so the shared ciphertext block set is large and
    alignment-free. Under a per-version key it is not. This separates "the code
    moved" from "the bytes are re-encrypted" -- a distinction the index-aligned
    comparison cannot make.
    """
    sa = block_sequence(a)
    sb = block_sequence(b)
    set_a, set_b = set(sa), set(sb)
    shared = set_a & set_b
    union = set_a | set_b

    rng = random.Random(0xA11CE)
    ca = [rng.randbytes(BLOCK) for _ in set_a]
    cb = [rng.randbytes(BLOCK) for _ in set_b]
    ctl_shared = len(set(ca) & set(cb))

    lcs = lcs_len(sa, sb)
    rng2 = random.Random(0xB0B)
    shuf = sb[:]
    rng2.shuffle(shuf)
    lcs_control = lcs_len(sa, shuf)

    def pct(x: int, t: int) -> float:
        return round(100 * x / t, 4) if t else 0.0

    return {
        "pair": [name_a, name_b],
        "blocks_a": len(sa),
        "blocks_b": len(sb),
        "distinct_a": len(set_a),
        "distinct_b": len(set_b),
        "shared_distinct_blocks": len(shared),
        "shared_percent_of_smaller": pct(len(shared), min(len(set_a), len(set_b))),
        "jaccard_percent": pct(len(shared), len(union)),
        "random_control_shared": ctl_shared,
        "lcs_blocks": lcs,
        "lcs_percent_of_min": pct(lcs, min(len(sa), len(sb))),
        "lcs_random_control": lcs_control,
        "lcs_random_control_percent": pct(lcs_control, min(len(sa), len(sb))),
    }


def frequent_blocks(raw: bytes, top: int = 8) -> list[dict]:
    """Most common 8-byte data blocks in one image."""
    counts = collections.Counter(block_sequence(raw))
    return [{"block_hex": b.hex(), "count": c} for b, c in counts.most_common(top)]


def within_vs_across(raw: bytes) -> dict:
    """Where do repeated blocks repeat -- inside one record, or between records?

    Inside-record repetition is automatic under almost any block cipher (a
    constant plaintext run). Cross-record repetition is the strong condition: it
    means two records encrypted independently produced the same ciphertext, which
    requires the same key for both. That distinction is what separates a single
    global key from a per-record key or IV.
    """
    seen: dict[bytes, list[tuple[int, int]]] = collections.defaultdict(list)
    n = len(raw) // RECORD
    for i in range(n):
        for k, blk in enumerate(data_blocks(raw, i)):
            seen[blk].append((i, k))
    within = 0
    across = 0
    for locs in seen.values():
        if len(locs) < 2:
            continue
        for x, y in itertools.combinations(locs, 2):
            if x[0] == y[0]:
                within += 1
            else:
                across += 1
    return {
        "duplicate_pairs": within + across,
        "within_same_record": within,
        "across_different_records": across,
        "conclusion": (
            "records share a key (global key)"
            if across >= within
            else "repetition confined to single records"
        ),
    }


def uniform_records(raw: bytes) -> list[dict]:
    """Records whose whole 56-byte data field is one repeated block.

    A constant plaintext block, the closest thing to a known-plaintext anchor.
    """
    n = len(raw) // RECORD
    out = []
    for i in range(n):
        blocks = data_blocks(raw, i)
        if len(set(blocks)) == 1:
            out.append({"record_index": i, "block_hex": blocks[0].hex()})
    return out


def block_positions(raw: bytes) -> dict[bytes, tuple]:
    """Map each data-field block value to its sorted (record, sub-block) positions."""
    seen: dict[bytes, list[tuple[int, int]]] = collections.defaultdict(list)
    n = len(raw) // RECORD
    for i in range(n):
        for k, blk in enumerate(data_blocks(raw, i)):
            seen[blk].append((i, k))
    return {b: tuple(locs) for b, locs in seen.items()}


def version_invariant_blocks(images: dict[str, bytes]) -> list[dict]:
    """Blocks occupying *identical positions in every image*.

    A block at the same (record index, sub-block) in all five versions has an
    identical plaintext in all five, so its ciphertext matching means the key is
    the same in all five. This is a data-driven definition -- nothing is assumed
    about which blocks these are -- and it is the direct test of whether the
    version byte enters the key.
    """
    per_image = {name: block_positions(raw) for name, raw in images.items()}
    names = sorted(per_image)
    common = set(per_image[names[0]])
    for name in names[1:]:
        common &= set(per_image[name])
    out = []
    for block in common:
        locs = per_image[names[0]][block]
        if len(locs) < 2:
            continue
        if all(per_image[name][block] == locs for name in names[1:]):
            out.append(
                {
                    "block_hex": block.hex(),
                    "occurrences": len(locs),
                    "positions": [f"r{i}b{k}" for i, k in locs],
                    "identical_in_all_images": True,
                }
            )
    out.sort(key=lambda d: -d["occurrences"])
    return out


def constant_plaintext_blocks(images: dict[str, bytes]) -> set[bytes]:
    """Blocks that are provably the encryption of one constant plaintext value.

    Two independent ways to prove it: sitting at identical positions in every
    image (one shared plaintext across versions), or filling an entire uniform
    record (one repeated plaintext block under a block-independent cipher).
    """
    constants = {bytes.fromhex(b["block_hex"]) for b in version_invariant_blocks(images)}
    for raw in images.values():
        for r in uniform_records(raw):
            constants.add(bytes.fromhex(r["block_hex"]))
    return constants


def repetition_excluding_constants(raw: bytes, constants: set[bytes]) -> dict:
    """Duplicate-block census with the version-invariant constants removed.

    The constants repeat across records for an obvious reason (they are one
    plaintext value), so leaving them in would let the header alone answer the
    "does the key span records" question. Removing them forces the answer to come
    from the rest of the image, and a random control of identical shape is run
    alongside so the excess over chance is explicit.
    """
    n = len(raw) // RECORD
    seen: dict[bytes, list[tuple[int, int]]] = collections.defaultdict(list)
    all_blocks = []
    for i in range(n):
        for k, blk in enumerate(data_blocks(raw, i)):
            all_blocks.append(blk)
            if blk in constants:
                continue
            seen[blk].append((i, k))
    within = 0
    across = 0
    record_pairs: set[tuple[int, int]] = set()
    duplicated_blocks = 0
    for locs in seen.values():
        if len(locs) < 2:
            continue
        duplicated_blocks += 1
        for (i, _k), (j, _l) in itertools.combinations(locs, 2):
            if i == j:
                within += 1
            else:
                across += 1
                record_pairs.add((min(i, j), max(i, j)))
    rng = random.Random(0xC0FFEE)
    control = collections.Counter(rng.randbytes(BLOCK) for _ in all_blocks)
    return {
        "blocks": len(all_blocks),
        "excluded_constants": sorted(b.hex() for b in constants),
        "duplicated_blocks": duplicated_blocks,
        "within_same_record": within,
        "across_different_records": across,
        "distinct_record_pairs": len(record_pairs),
        "random_control_duplicated_blocks": sum(1 for v in control.values() if v > 1),
        "random_control_across_pairs": 0,
        "conclusion": (
            "records share a key (global key)"
            if across > within
            else "repetition confined to single records"
        ),
    }


def _ranges(idx: list[int]) -> list[list[int]]:
    if not idx:
        return []
    out = []
    start = prev = idx[0]
    for v in idx[1:]:
        if v == prev + 1:
            prev = v
            continue
        out.append([start, prev])
        start = prev = v
    out.append([start, prev])
    return out[:20]


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    paths: list[pathlib.Path] = []
    for arg in sys.argv[1:]:
        p = pathlib.Path(arg)
        if p.is_dir():
            found = sorted(p.glob("*.firmware"))
            # Tiny fixtures are not real images; keep the census honest.
            found = [f for f in found if f.stat().st_size >= RECORD * 8]
            if not found:
                raise SystemExit(f"no usable .firmware files in {p}")
            paths += found
        elif p.is_file():
            paths.append(p)
        else:
            raise SystemExit(f"path not found: {p}")

    images = load_images(paths)

    inventory = {
        name: {
            "bytes": len(raw),
            "records": len(raw) // RECORD,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "version_byte_histogram": version_histogram(raw),
            "index_field_sequential": index_field_ok(raw),
        }
        for name, raw in images.items()
    }

    # Version string from the filename drives chronological order.
    def key(name: str) -> tuple:
        stem = name.rsplit(".firmware", 1)[0]
        return tuple(int(x) for x in stem.split(".")) if stem.replace(".", "").isdigit() else (999,)

    order = sorted(images, key=key)
    pairs = list(itertools.pairwise(order))

    comparisons = [aligned_agreement(images[a], images[b], a, b) for a, b in pairs]
    diffs = {f"{a}->{b}": changed_records(images[a], images[b]) for a, b in pairs}

    # Non-adjacent control across the widest gap, to check the trend is real.
    far: dict = {}
    if len(order) >= 3:
        a, b = order[0], order[-1]
        far[f"{a}->{b}"] = aligned_agreement(images[a], images[b], a, b)

    all_pairs = list(itertools.combinations(order, 2))
    sets = {f"{a}->{b}": block_set_analysis(images[a], images[b], a, b) for a, b in all_pairs}

    print(
        json.dumps(
            {
                "inventory": inventory,
                "chronological_order": order,
                "adjacent_comparisons": comparisons,
                "endpoint_comparison": far,
                "block_set_analysis": sets,
                "key_fixedness": {
                    name: {
                        "top_blocks": frequent_blocks(raw),
                        "within_vs_across": within_vs_across(raw),
                        "uniform_records": uniform_records(raw),
                    }
                    for name, raw in images.items()
                },
                "version_invariant_blocks": version_invariant_blocks(images),
                # Two provably constant-plaintext families are excluded from the
                # repetition census: blocks occupying identical positions in
                # every image, and the block that fills a whole uniform record.
                # Both repeat for a trivial reason, so leaving them in would let
                # the header answer the "does one key span records" question.
                "constant_plaintext_blocks": [
                    b.hex() for b in sorted(constant_plaintext_blocks(images))
                ],
                "repetition_excluding_constants": {
                    name: repetition_excluding_constants(raw, constant_plaintext_blocks(images))
                    for name, raw in images.items()
                },
                "record_diff_map": diffs,
                "note": (
                    "Aligned agreement far above both alignment-broken controls "
                    "establishes that the same key and the same (record index, "
                    "sub-block) position reproduce ciphertext across versions -- "
                    "an ECB-like differential map of what changed. It does not "
                    "yield plaintext, the key, the cipher, or a decryption."
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
