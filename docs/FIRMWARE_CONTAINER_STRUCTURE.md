# Firmware container: block structure and cipher mode

2026-10-16. Extends [the device dossier](DEVICE_DOSSIER.md) §4 and
[the firmware-app route](FIRMWARE_APP_ROUTE.md).

> **Partly superseded the same day by
> [key scope and recovered checksum](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md).** That
> pass solved the trailer from the version series, so three statements below are
> no longer current: the checksum is **no longer unidentified**, record 170's
> constant plaintext **is now known** (56 zero bytes), and the key scope is
> **demonstrated** rather than inferred from the images being generic. The
> structural results in §1 and the affine exclusion in §3 stand as written.

## Conclusion

The 56-byte data field of each record is encrypted **blockwise and
position-independently** — ECB, or an equivalent per-block construction — in
**8-byte blocks**, behind a plaintext 3-byte header. And the two-byte trailer is
**not a checksum of the bytes the file stores**; it must be the checksum of the
decrypted plaintext.

The second result is the more valuable one, because it **retires** a large body
of work. Every attempt to find the container's checksum has been aimed at the
wrong side of the decryption.

On-device probing was **not** performed: the tray is running and currently holds
the HID device, so the device was left alone. Everything here is offline analysis
of the five stored images. No flashing, loader entry, erase, reset or mode change
occurred, and none is implied.

## 1. The mode is position-independent

A ciphertext block's value does not depend on where it sits in the record. From
870 records across the five images:

| Measure | Result |
| --- | ---: |
| Distinct 8-byte data blocks | 4,837 |
| Seen at **more than one** sub-position | **517 (10.69%)** |
| Random control duplicated blocks | **0 / 6,090** |

Blocks that reuse a value across positions include
`fe3a08f980cc3a3b` and `e9b356fc9fc49889`, each observed at all seven positions.

That is exclusionary, and it is the strongest structural result this project has
on the container:

- **CBC** chains block `k` to block `k-1`, so a repeated plaintext block at
  different positions produces *different* ciphertext. Cross-position reuse cannot
  happen.
- **CTR**, and stream modes generally, use a position- or counter-dependent
  keystream, so plaintext repetition does not reproduce ciphertext at all.
- A **fixed repeating XOR mask** is already excluded, because it would make the
  trailer affine in the stored bytes (see §3) — and it is not.

What remains is blockwise independent encryption with the same key and no
chaining: ECB, or an equivalent construction.

**Block size.** 56 = **7 × 8** exactly, and a data-aligned split (offset 3)
outperforms a record-aligned one at every block size tested — consistent with the
3-byte header being a plaintext field outside the encrypted region. Duplicate
counts exceed a zero random control at every size and alignment:

| Blocks | Duplicates | Random control | Excess |
| --- | ---: | ---: | ---: |
| 4 bytes, data-aligned | 2,506 | 0 | 2,506 |
| 8 bytes, data-aligned | 1,253 | 0 | 1,253 |
| 16 bytes, data-aligned | 284 | 0 | 284 |
| 4 / 8 / 16 bytes, record-aligned | 1,937 / 684 / 139 | 0 | same |

## 2. One record is a constant plaintext block

The final record of 1.5.0 (index 170) has a 56-byte data field consisting of the
single value `e9b356fc9fc49889` repeated across all seven block slots. Under
position-independent block encryption that is the encryption of a **constant
plaintext block** — most plausibly end-of-image padding (all-zero or all-`0xFF`).

It is the nearest thing to a known-plaintext candidate the files offer. It does
**not** unlock the image: recovering a key from one known plaintext/ciphertext
block pair is not possible for any of the 8-byte-block ciphers in scope. Only
1.5.0 shows this; the other images' final records are not uniform.

**Superseded:** the constant is now identified as **56 zero bytes**, because the
recovered trailer CRC reproduces this record's trailer exactly for that value and
for no other. See
[key scope and recovered checksum](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md) §3.

## 3. Why every checksum search failed

This is the finding worth acting on.

**CRC-16 is affine over GF(2).** For any fixed polynomial, initial value, final
XOR, reflection convention and message length, a CRC is a GF(2)-linear function of
the message bits plus a constant. So if the trailer were a CRC-16 of the record's
own 59 stored bytes, it would be an **affine function of those bytes** — in *every*
CRC parameterisation, including all reflected variants, since bit-order reflection
is itself linear.

The existing evidence tests precisely that class, and rejects it
(`perf/firmware-models-2026-10-16/whole-affine.json`):

```text
scope: "Any affine mapping of the complete 59 stored header/data bytes into the
        stored 16-bit trailer, shared across all versions; no CRC polynomial
        assumption"
first_contradiction: {"version": "1.3.0", "record_index": 132,
                      "examined_records": 485, "rank": 459}
consistent: false
```

That solver was validated with positive controls, including an **arbitrary binary
affine transform with cross-byte mixing**, which it accepts, and a one-bit
corruption, which it rejects (`perf/firmware-models-2026-10-16/byte-models.py`,
lines 52-60). So the test genuinely covers the affine class, which is the correct
domain for a linear checksum.

A simpler independent check agrees that the trailer does not follow from the data
field alone: of 838 distinct 56-byte data fields, **32 carry conflicting
trailers**.

**What this means.** The trailer is not a CRC-16 of the stored bytes under any
parameterisation, yet the vendor documents the block as written only if a CRC-16
passes. The two facts fit together in exactly one way: **the checksum is computed
over the decrypted plaintext.** (A second reading — that the trailer is itself
encrypted — also fits, and also excludes "the trailer is the CRC of what you can
see".)

Two consequences:

1. The trailer is **not** something the host can validate from the stored bytes.
   It is a 16-bit constraint on the plaintext.
2. Searching for a CRC of the stored bytes is now **closed**, not merely
   unsuccessful. The 36-variant sweep, the polynomial codeword search and the
   period-1/2/4/8 substitution models were all aimed at the wrong side of the
   decryption. This explains those results rather than leaving them as a list of
   failures.

**Update:** the correct-side search has since succeeded. The trailer is CRC-16
with the reflected `0x8005` polynomial over the 59 plaintext bytes
`version || index || data`, so it *is* directly computable for any candidate
plaintext, and it functions as a verification oracle rather than a dead end. See
[key scope and recovered checksum](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md) §2–§3.

## 4. What this does and does not buy

**Does.** A structural model of the container, and a single coherent explanation
for a long list of negative results. It also narrows the cipher to 8-byte-block
families and rules out an entire class of modes, so future cryptanalysis has a
much smaller space to search.

**Does not.** The plaintext, the key, the cipher or the MCU.

- Duplicate blocks expose plaintext **equality**, never plaintext content. A
  codebook attack needs guessed plaintexts *and* an oracle; the only oracle is the
  device, and using it means writing to flash.
- ECB identification narrows the family to TEA/XTEA, DES, Blowfish, CAST, IDEA and
  similar. The existing private search over 48,628 decoder representations of those
  families found no survivor on three interior 1.5.0 records, and nothing here
  changes that.
- Established: mode and block size. Not established: which cipher, which key, or
  how to author an image the controller accepts.

## 5. A note on the one key that would matter

Because the container is decryptable by the controller, the key lives in the
loader. And because the *same* image is offered to every NL82K2 unit — 1.1.0
through 1.5.0 are generic, not per-serial — the key is **firmware-wide, not
per-device**.

That cuts both ways, and both directions are worth stating:

- It means a single successful read of one unit's loader would decrypt images for
  every unit of this model. The effort would not be repeated per device.
- It also means there is no per-device secret to exploit, and no way to derive the
  key from anything the host can read. The device's serial number and its
  documented `0x0E` random-number query are not inputs to it; the images are
  identical across units, which proves nothing per-device is involved.

## Reproduction

```bash
cd perf/firmware-container-structure-2026-10-16
python3 container_structure.py <images-dir> > results.json
ruff check container_structure.py
```

Evidence, controls and limits:
[perf/firmware-container-structure-2026-10-16](../perf/firmware-container-structure-2026-10-16/README.md)

## Limits

- Five images of one product from one vendor bucket. Other production revisions are
  not covered.
- "ECB-like" is inferred from position-independent value reuse. Position
  independence is established; a formal distinction between ECB and every
  conceivable equivalent construction is not.
- Record 170 of 1.5.0 identifies a constant plaintext block; its value is
  established in
  [key scope and recovered checksum](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md) §3.
- No cipher, key, MCU or recovery route is identified, and no device operation
  occurred.
