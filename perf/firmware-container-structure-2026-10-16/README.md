# Container block structure (16 October 2026)

Extends [docs/FIRMWARE_CONTAINER_STRUCTURE.md](../../docs/FIRMWARE_CONTAINER_STRUCTURE.md)
and [docs/DEVICE_DOSSIER.md](../../docs/DEVICE_DOSSIER.md) §4.

Two questions, both answerable offline from the five official images: **what
block granularity and what cipher mode does the container use?**, and **why has
every search for its checksum failed?**

Offline only. No USB, network, flash, loader entry or device operation. No image
bytes are reproduced here; the script emits aggregates only.

## Script

`container_structure.py` — standard library only, bounded, no side effects.

```bash
python3 container_structure.py <images-dir-or-file>... > results.json
ruff check container_structure.py
```

A missing path is a hard error, and a file whose length is not a multiple of 61
is rejected, so a bad input cannot masquerade as a clean result.

Record framing, per vendor wiki revision 1:
`version(1) | big-endian index(2) | data(56) | CRC-16(2)` = 61 bytes.

## 1. Duplicate blocks far exceed chance at every alignment

`results.json`, 870 records across the five images. Observed duplicate instances
against a same-size random control of identical shape:

| Blocks | Distinct | Duplicates | Random control | Excess |
| --- | ---: | ---: | ---: | ---: |
| 4 bytes, aligned to data (offset 3) | 9,674 | 2,506 | 0 | **2,506** |
| 4 bytes, aligned to record (offset 0) | 11,113 | 1,937 | 0 | **1,937** |
| **8 bytes, aligned to data (offset 3)** | **4,837** | **1,253** | 0 | **1,253** |
| 8 bytes, aligned to record (offset 0) | 5,406 | 684 | 0 | **684** |
| 16 bytes, aligned to data (offset 3) | 2,326 | 284 | 0 | **284** |
| 16 bytes, aligned to record (offset 0) | 2,471 | 139 | 0 | **139** |

The random control is exactly zero everywhere, which is expected: for 8-byte
blocks, ~6,090 draws from 2^64 values predict about 10^-12 collisions. So the
repeats are structural, not incidental.

Note that the **data-aligned** split (offset 3) beats the record-aligned split at
every block size. That is consistent with the 3-byte header being a separate
plaintext field and the 56 data bytes being the encrypted region.

## 2. The encryption is position-independent — ECB-like

The decisive test. A ciphertext block's value must not depend on *where* inside
the record it sits.

| Measure | Result |
| --- | ---: |
| Distinct 8-byte data blocks | 4,837 |
| Seen at **more than one** sub-position | **517 (10.69%)** |
| Random control duplicated blocks | **0 / 6,090** |

Examples:

```text
fe3a08f980cc3a3b -> positions 0,1,2,3,4,5,6
e9b356fc9fc49889 -> positions 0,1,2,3,4,5,6
626fc3c233910c38 -> positions 1,2,3,4,5,6
4bd36241deec1bad -> positions 0,2,3,4,5,6
```

This is a strong constraint, and it is **exclusionary**:

- Under **CBC**, block `k`'s ciphertext depends on block `k-1`'s ciphertext. A
  repeated plaintext block at two different positions therefore yields *different*
  ciphertext. It cannot reuse a value across positions unless the plaintext is
  constant across whole runs — which 517 scattered blocks are not.
- Under **CTR** (or any stream mode) with a position-dependent nonce/counter, the
  keystream differs per position, so plaintext repetition does **not** reproduce
  ciphertext. Repeats would simply not occur.
- Under a **fixed repeating XOR mask** the earlier work already showed the trailer
  would be affine in the stored bytes. It is not (see §3).

So the data field is encrypted **blockwise and independently, with the same key
and no chaining or position dependence** — ECB, or an equivalent per-block
construction.

Supporting the 8-byte granularity: 56 = **7 × 8 exactly**, and the data-aligned
split outperforms the record-aligned split at every block size tested.

## 3. One record is a constant plaintext block

`uniform_data_records`:

```text
1.5.0.firmware -> record index 170, block e9b356fc9fc49889 (repeated across all 7 slots)
```

The final record of 1.5.0 has a data field consisting of one 8-byte value repeated
seven times. Under ECB that is the encryption of a **constant plaintext block**,
most plausibly end-of-image padding (all-zero or all-`0xFF`). It is the nearest
thing to a known-plaintext candidate the files contain — but see §4 for why it
does not by itself unlock anything.

Only 1.5.0 shows this; the earlier images' final records are not uniform.

## 4. Why the checksum searches failed

This is the most useful result of the pass, because it **retires** a line of work
that has consumed substantial effort (36 CRC variants, a polynomial codeword
search, period 1/2/4/8 byte-substitution models, Z3/SAT runs).

**CRC-16 is affine over GF(2).** For any fixed polynomial, initial value, final
XOR, reflection convention and message length, the checksum is a GF(2)-linear
function of the message bits, plus a constant. Therefore, if the trailer were a
CRC-16 of the record's own stored bytes, the trailer would be an **affine function
of those bytes** in every parameterisation.

The existing evidence tests exactly that, and rejects it:

```text
perf/firmware-models-2026-10-16/whole-affine.json
  scope: "Any affine mapping of the complete 59 stored header/data bytes into the
          stored 16-bit trailer, shared across all versions; no CRC polynomial
          assumption"
  records_available: 870
  first_contradiction: {"version": "1.3.0", "record_index": 132,
                        "examined_records": 485, "rank": 459}
  consistent: false
```

That solver was validated with positive controls, including an **arbitrary binary
affine transform with cross-byte mixing**, which it accepts, and a one-bit
corruption, which it rejects (`byte-models.py` lines 52-60). So the test has real
power over the GF(2) affine class — which is the correct domain for CRC.

An independent and much simpler check agrees that the trailer does not follow from
the data alone:

| Measure | Result |
| --- | ---: |
| Distinct 56-byte data fields | 838 |
| Data fields with **conflicting** trailers | **32** |

**Conclusion.** The two-byte trailer is **not** a CRC-16 of the stored bytes under
any parameterisation. Yet the vendor documents the block as written only if a
CRC-16 passes. Both facts hold together in one way: **the checksum is computed
over the decrypted plaintext, not over what the file stores.** That is why every
search for a CRC of the stored bytes was doomed, and it is an independent
confirmation that the data field really is ciphertext.

A secondary possibility — that the trailer is itself encrypted — is also
consistent with the evidence. Both readings exclude "the trailer is the CRC of the
bytes you can see."

## What this buys, and what it does not

**Buys.** A real structural model: 8-byte block granularity, position-independent
(ECB-like) block encryption of the 56-byte data field, a separate plaintext 3-byte
header, and a checksum that lives on the far side of the decryption. It converts a
long list of "failed" results into a single coherent explanation, and it tells
future work where *not* to look.

**Does not buy.** The plaintext, the key, the cipher or the MCU. Specifically:

- Duplicate ciphertext blocks reveal plaintext **equality**, not plaintext content.
  A codebook attack needs guessed plaintexts plus a per-guess oracle; the only
  oracle is the device, and using it means writing to flash.
- ECB identification narrows the cipher to 8-byte-block families (TEA/XTEA, DES,
  Blowfish, CAST, IDEA and similar). The existing private search over 48,628
  decoder representations of those families found no survivor on three interior
  1.5.0 records, and this pass does not change that.
- Established here: the mode and the block size. **Not** established: which cipher,
  which key, or how to author an image the controller accepts.

## Reproduction

Private inputs are the five stored images (pinned in
[docs/DEVICE_DOSSIER.md](../../docs/DEVICE_DOSSIER.md) §4) and the existing affine
solver in `perf/firmware-models-2026-10-16`. Neither is redistributed here.

```bash
cd perf/firmware-container-structure-2026-10-16
python3 container_structure.py <images-dir> > results.json
ruff check container_structure.py
```

## Limits

- Five images, all one product, all from one vendor bucket. The structural model is
  inferred from these files; different production revisions are not covered.
- "ECB-like" is an inference from position-independent value reuse. This pass
  establishes position independence; it does not formally distinguish ECB from
  every conceivable equivalent construction.
- The result on 1.5.0 record 170 identifies a *constant plaintext block*, not what
  that constant is.
- No cipher, key, MCU or recovery route is identified. No device operation occurred.
