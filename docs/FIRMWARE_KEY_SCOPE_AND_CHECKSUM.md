# Firmware container: fixed key scope and recovered checksum

2026-10-16. Extends [the container structure](FIRMWARE_CONTAINER_STRUCTURE.md)
and supersedes two of its open items: the container trailer is now **identified**,
and the plaintext of its constant block is now **known**. It also upgrades the
key-scope claim from inference to demonstration.

## Conclusion

The firmware container is encrypted with **one fixed key, shared by every record
and by every firmware version**, in **position-independent 8-byte blocks** with
real intra-block mixing. The two-byte trailer is **CRC-16 with the reflected
`0x8005` polynomial over the 59 plaintext bytes `version || index || data`**,
stored big-endian.

That yields a **full known-plaintext block pair**:

```text
E_k(00 00 00 00 00 00 00 00) = e9b356fc9fc49889
```

It does **not** yield the key, the plaintext image, or the cipher. The important
distinction: this is now a *checksum we can compute* and a *verified plaintext
anchor*, where before it was neither.

On-device probing was **not** performed — the tray is running and holds the HID
device. Everything below is offline analysis of the five stored images. No
flashing, loader entry, erase, reset or mode change occurred, and none is implied.

## 1. One fixed key, not one per record or per version

Two ciphertext blocks behave identically across the whole version series:

| Constant block | Position | Occurrences per version |
| --- | --- | --- |
| `fe3a08f980cc3a3b` | records 0 (sub-blocks 2–6) and 1 (0–1) — **identical indices in all five images** | 7, 7, 7, 7, 7 |
| `e9b356fc9fc49889` | image tail — records 174–175 / 174–175 / 175–176 / 168–169 / 169–170 | 8, 6, 5, 5, 10 |

The first is a constant *position*; the second is a constant *offset from the
end*. Both are found mechanically — one by occupying identical positions in every
image, the other by filling an entire uniform record — rather than assumed.

A block appearing at the *same positions* in all five versions means
`E(plaintext)` is the same in all five, so the *version byte does not enter the
key*. A per-version key, a per-device key, and any challenge-response derivation
are all excluded. (§5 of the earlier document argued this from the images being
generic; it is now shown directly.)

That leaves the key scoped to the record. Excluding those two constant blocks,
repeated ciphertext still recurs **between different records** far more than
within one:

| Version | Cross-record duplicate pairs | Within-record | Distinct record pairs | Random control |
| --- | ---: | ---: | ---: | ---: |
| 1.1.0 | **42** | 5 | 31 | 0 |
| 1.2.0 | **42** | 3 | 30 | 0 |
| 1.3.0 | **55** | 5 | 37 | 0 |
| 1.4.0 | **50** | 5 | 32 | 0 |
| 1.5.0 | **42** | 5 | 29 | 0 |

Two records encrypted independently produced the *same* ciphertext, across
records 9–11, 18–20, 25–28, 99–100, 106–107, 148–151, 155–158 and others — inside
the data region, not just the header. That requires one shared key, so **the key
is global to the image, not per-record and not index-derived.**

With position independence already established, the container is ECB-like under a
single fixed key. This is what makes the encryption differencing in §2 legal.

## 2. The trailer is CRC-16 over the plaintext

Under a fixed-key block cipher, a ciphertext block repeated at the same position
in two versions means the **plaintext** block is identical. Records that are
byte-identical between two versions therefore differ only in the version byte:

| Pair | Identical-plaintext records | Trailer XOR | Distinct XOR values |
| --- | ---: | --- | ---: |
| 1.1.0 → 1.2.0 (`Δversion = 0x03`) | 26 | `03f0` | **1** |
| 1.3.0 → 1.4.0 (`Δversion = 0x07`) | 6 | `06b0` | **1** |

A CRC is affine over GF(2), so for messages of equal length

```text
CRC(M1) ^ CRC(M2) = CRC_linear(M1 ^ M2)
```

Everything except the version byte cancels, so the trailer XOR must be a **single
constant** per pair. It is, across all 26 and all 6 records. Those are two
independent equations in the unknown polynomial that need **no plaintext at all**.

Solving them over the standard polynomial catalogue, both bit directions,
message lengths 57–65 and every difference position leaves 16 candidates in two
families:

| Polynomial | Proper reflected CRC? | Difference position | Verdict |
| --- | --- | --- | --- |
| `0x8005` reflected = `0xa001` | yes (x⁰ term set) | message **head**, exactly 58 bytes following → **59-byte message** | **kept** — 59 = version(1)+index(2)+data(56) |
| `0xa080` | no (x⁰ clear) | position 50–58, version byte at the message *end* | rejected — improper polynomial, and contradicts the wire layout |

So the trailer covers exactly the 59 bytes `version || index || plaintext`, with
the version byte first, and the two trailer bytes are not part of the message.
`init` and `xorout` cancel in a difference and are not fixed by these
constraints — they are fixed by §3.

## 3. A verified known-plaintext block

`1.5.0` record 170 is the only record in the series whose entire 56-byte data
field is one repeated ciphertext block. Under a block-independent cipher its
plaintext is 56 copies of one byte, so the trailer is fully predicted by the
candidate CRC and that byte.

Of 4096 blind combinations (2 surviving polynomials × 2 inits × 2 xorouts × 256
byte values × 2 byte orders), **exactly one** reproduces the observed trailer:
CRC-16/MODBUS, `init = 0xFFFF`, `xorout = 0x0000`, big-endian, with a plaintext of
**56 zero bytes**. Expected false positives for that sweep are **0.12**, so this
corroborates a pre-specified candidate rather than discovering one.

Two results follow.

**A known-plaintext anchor.** `E_k(00×8) = e9b356fc9fc49889`.

**The cipher mixes within the block.** That ciphertext block has eight *distinct*
bytes. Any byte-wise substitution or transposition would map eight identical
input bytes to eight identical output bytes. So the transformation is a genuine
mixing construction over the full 64-bit block, not a byte-wise S-box, not a byte
permutation, and not a fixed XOR mask (see §4).

## 4. The exclusion this settles

The earlier document rejected a fixed XOR mask *conditionally*, on the assumption
that the trailer is a checksum of the plaintext. That assumption is now a
finding, so the exclusion is firm.

If the stored bytes were the plaintext XOR a fixed mask — repeating or
position-dependent, but constant across versions — then the trailer, being a CRC
of the plaintext, would be an affine function of the stored bytes. It is not: the
affine-class solver rejects it with a validated cross-byte affine positive
control. **The mapping from stored bytes to plaintext is genuinely nonlinear.**

## 5. What this changes, and what it does not

**Changes.** The trailer is no longer an unobservable 16-bit constraint but a
**checksum we can compute for any candidate plaintext**, which turns it into a
verification oracle rather than a dead end. A plaintext block is now known and
independently confirmed. The key scope is demonstrated rather
than assumed, which retires per-version, per-device and per-record key
hypotheses, and with them the idea that the documented `0x0E` random-number
query has any role here.

**Does not change.** Access.

- `E_k(0⁶⁴)` is **one point** of the permutation. It decrypts no other block; the
  paper search over 48,628 decoder representations of the 8-byte-block families
  still has no survivor, and one known pair does not supply a 128-bit key.
- The anchor has since been used as a filter over **key-source classes** rather
  than decoder families: human-chosen ASCII keys, vendor vocabulary, two-word
  compounds, the protocol's own magic numbers, vendor crypto literals, weak
  constants, single-32-bit-word keys and 4-byte-repeated keys. All are negative
  ([perf/firmware-key-search-2026-10-17](../perf/firmware-key-search-2026-10-17/README.md)).
  Read carefully, that is a statement about plausible *authoring habits*: the
  exhaustive part covers `5 × 2³²` keys, about `2⁻⁹⁶` of the key space, so it is
  not a cryptanalytic bound. XXTEA remains an untested gap inside that family, and
  is recorded as such rather than counted as covered.
- The checksum oracle needs a *candidate plaintext* to test. It cannot generate
  one.
- The key still lives only where the controller can read it. The host holds none:
  the updater writes the downloaded image verbatim.

The single highest-value open lead is unchanged and still gated: the controller
decrypts, so its flash holds plaintext firmware and its loader holds the key, but
the official protocol documents no application-flash readback, and loader entry
remains prohibited without a proven independent recovery route.

## Reproduction

```bash
cd perf/firmware-version-diff-2026-10-16
python3 version_diff.py  <images-dir>... > results.json
python3 trailer_crc.py   <images-dir>... > trailer_crc.json
```

The key-source search is separate, and self-gating — it must pass its controls
before any negative from it counts:

```bash
cd perf/firmware-key-search-2026-10-17
python3 key_search.py --self-test
python3 key_search.py --images <images-dir>
cc -O2 -fopenmp -o key_sweep key_sweep.c
./key_sweep --self-test
OMP_NUM_THREADS=16 ./key_sweep rep 32
```

Evidence, controls and limits:
[perf/firmware-version-diff-2026-10-16](../perf/firmware-version-diff-2026-10-16/README.md)

## Limits

- Five images of one product. Other production revisions are not covered.
- `init`/`xorout` are constrained only by the third test, not by the
  version-difference constraints, which are deliberately insensitive to them.
- The record-170 corroboration has an expected false-positive count of 0.12,
  not zero. It is strong support, not proof.
- No decryption of the firmware body, no key, no cipher, no MCU, and no device
  operation of any kind.
