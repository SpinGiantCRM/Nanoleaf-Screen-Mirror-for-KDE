# Firmware container: key scope, block structure and checksum recovered

Offline analysis of the five official NL82K2 `.firmware` images. Standard library
only, no USB, no network, no device operation, no decryption of the firmware
body. Raw images stay private; the JSON results carry aggregates and derived
block values.

Framing examined (vendor wiki revision 1):

```text
version(1) | big-endian block index(2) | data(56) | trailer(2) = 61 bytes
```

## Headline results

1. **One fixed key for every record and every version.** The eight-byte block
   `fe3a08f980cc3a3b` occurs **exactly seven times, at exactly the same seven
   positions, in all five versions** — record 0 sub-blocks 2–6 and record 1
   sub-blocks 0–1. A per-version or per-device key cannot produce that.
   `e9b356fc9fc49889` behaves the same way at the image tail. Both are
   constant-plaintext blocks encrypted under one key. The two are found
   mechanically, not assumed: one by occupying identical positions in every
   image, the other by filling an entire uniform record.
2. **The key is per-image, not per-record.** Excluding both provably constant
   plaintext blocks, duplicate ciphertext still repeats *between different
   records* far more than within one: 42/42/55/50/42 cross-record pairs against
   5/3/5/5/5 within-record pairs, spread over 29–37 distinct record pairs, with a
   random control of **0** duplicated blocks at the same shape. Two independently
   encrypted records producing identical ciphertext requires one shared key.
3. **The trailer is CRC-16 over the *plaintext*, and its parameters are now
   pinned** — from two plaintext-free constraints, see below.
4. **One full known-plaintext block pair.** The only record in the series whose
   whole data field is one repeated ciphertext block is `1.5.0` record 170. Under
   a block-independent cipher that means its plaintext is 56 copies of a single
   byte. CRC-16/MODBUS with `init = 0xFFFF` reproduces its observed trailer
   exactly for a plaintext of 56 zero bytes, and for no other byte value. Hence

   ```text
   E_k(00 00 00 00 00 00 00 00) = e9b356fc9fc49889
   ```

   That ciphertext block has **eight distinct bytes**, which rules out any
   byte-wise substitution or transposition inside the block: eight identical
   input bytes would have to yield eight identical output bytes. The cipher
   genuinely mixes within the block.

## How the trailer was solved without any plaintext

Because the encryption is ECB-like under one fixed key, a repeated ciphertext
block at the same position in two versions means the **plaintext** block is
identical. That yields record pairs that differ in nothing but the version byte:

| Pair | Records with identical plaintext | Trailer XOR | Distinct XOR values |
| --- | ---: | --- | ---: |
| 1.1.0 → 1.2.0 | 26 | `03f0` | **1** |
| 1.3.0 → 1.4.0 | 6 | `06b0` | **1** |

A CRC is affine, so for equal-length messages
`CRC(M1) ^ CRC(M2) = CRC_linear(M1 ^ M2)`. With everything else cancelling, the
trailer XOR must be a **single constant** per pair — and it is, for every one of
the 26 and of the 6 records. That is two independent equations in the unknown
polynomial, needing no plaintext at all.

Solving them across the standard polynomial catalogue, both bit directions,
message lengths 57–65 and every difference position leaves 16 candidates, which
collapse to two polynomial families:

| Polynomial | Reflected form proper? | Position of the version-difference | Verdict |
| --- | --- | --- | --- |
| `0x8005` reflected (`0xa001`) | yes (x⁰ set) | message **head**, exactly 58 bytes after it → 59-byte message | **kept: 59 = version(1)+index(2)+data(56)** |
| `0xa080` | no (x⁰ clear) | position 50–58, i.e. the version byte at the *end* | rejected: improper poly and contradicts the wire layout |

So: **the trailer is CRC-16 with the reflected `0x8005` polynomial over the 59
bytes `version || index || plaintext`, stored big-endian.** The two trailer bytes
are not part of the covered message.

`init` and `xorout` cancel in a difference, so they are not fixed by these
constraints. The independent record-170 test fixes them: of 4096 blind
combinations (2 surviving polynomials × 2 inits × 2 xorouts × 256 plaintext
bytes × 2 byte orders), exactly one reproduces the observed trailer, and it is
CRC-16/MODBUS — `init 0xFFFF`, `xorout 0x0000`. Expected false positives for that
sweep are **0.12**, so it corroborates a pre-specified candidate rather than
discovering one.

## Structural map of the version series

| Image | Bytes | Records | Version byte |
| --- | ---: | ---: | --- |
| 1.1.0 | 10736 | 176 | `0x11` |
| 1.2.0 | 10736 | 176 | `0x12` |
| 1.3.0 | 10797 | 177 | `0x13` |
| 1.4.0 | 10370 | 170 | `0x14` |
| 1.5.0 | 10431 | 171 | `0x15` |

Every index field runs `0..n-1` in order. Aligned block agreement (same record
index, same sub-position) against two alignment-broken controls:

| Pair | Aligned | Index-shuffled | Position-shuffled | Identical records | Longest run |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1.1.0 → 1.2.0 | **27.9221%** | 0.000% | 0.4898% | 14.7727% | 6 |
| 1.2.0 → 1.3.0 | 1.5422% | 0.000% | 0.0816% | 0.0000% | 0 |
| 1.3.0 → 1.4.0 | **17.4790%** | 0.000% | 0.0000% | 3.5294% | 1 |
| 1.4.0 → 1.5.0 | 1.7647% | 0.000% | 0.0840% | 0.0000% | 0 |
| 1.1.0 → 1.5.0 | 1.4202% | 0.000% | 0.0000% | 0.0000% | 0 |

Alignment carries real plaintext correspondence — up to 57× the position control
— which independently corroborates the position-independent block structure
established from a single image. Sharing is also order-preserving: the longest
common subsequence of data blocks is 478 (38.8%) for 1.1.0↔1.2.0 against a
shuffled control of 3.3%, and 221 (18.6%) against 2.6% for 1.3.0↔1.4.0. Across
all ten version pairs the random control for shared distinct blocks is **0**.

The low-agreement pairs are not an artefact of the differing record counts: LCS
is alignment-free, and it still collapses for 1.2.0→1.3.0 (4.46% against a 1.22%
control). Those releases genuinely changed almost the whole image.

## An exclusion this strengthens

The trailer is **not** an affine function of the stored bytes, so a fixed XOR
mask or a record-independent stream keystream cannot be the transformation: such
a mask would make a CRC of the plaintext an affine function of the stored bytes
too. This was previously a conditional deduction, resting on the assumption that
the trailer is a checksum of the plaintext. The CRC is now identified, so the
assumption is no longer a guess and the exclusion is firm. The mapping from
stored bytes to plaintext is genuinely nonlinear.

## Files

- `version_diff.py` → `results.json` — inventory, aligned-vs-control agreement,
  block-set/LCS sharing, key-fixedness, record diff map.
- `trailer_crc.py` → `trailer_crc.json` — trailer-XOR constraints, polynomial
  solve, improper-candidate rejection, hypothesis test with chance accounting.

## Reproduce

```bash
python3 version_diff.py <dir-with-.firmware-files>... > results.json
python3 trailer_crc.py  <dir-with-.firmware-files>... > trailer_crc.json
```

## Limits

- **No decryption and no key.** `E_k(0⁶⁴)` is a single point of the permutation;
  it does not decrypt any other block.
- `init`/`xorout` are fixed only by the third test, not by the version-difference
  constraints, which are deliberately insensitive to them.
- The record-170 corroboration has an expected false-positive count of 0.12, not
  zero. It is strong support, not proof.
- Nothing here was run against the device. No USB access, no probe, no flash, no
  loader entry; the running tray holds `/dev/hidraw3` throughout.
