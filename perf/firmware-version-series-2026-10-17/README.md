# Five-way series invariance: where the persistent bytes are

Offline analysis of the five official NL82K2 `.firmware` images, 17 October 2026.
Standard library only. No USB, no network, no device operation, no decryption.
Raw images stay private; `results.json` carries counts, positions and hashes.

Extends [the pairwise version diff](../firmware-version-diff-2026-10-16/README.md),
which compared the same five files two at a time. That view answered "what changed
between releases". It cannot answer the question the restore route depends on:

> Is any part of this image stable across the *whole* series?

Under ECB with one fixed key, identical ciphertext at the same (record index,
sub-block) means identical **plaintext**. A position identical in all five
versions is therefore a byte range that survived every release. If the container
carried a persistent board-revision description, this is where it would have to
be.

## Result: the persistent content is 4 records out of 170

| Measure | Value |
| --- | ---: |
| Records compared (all five versions present) | 170 |
| 8-byte sub-block positions compared | 1,190 |
| Positions identical in **all five** versions | **17** |
| Fraction of the image unchanged across the series | **1.43%** |
| Fraction changed at least once | **98.57%** |
| Records identical in all five versions | **0** |
| Records that changed in *every* sub-block | **166 / 170** |
| Control: same test with one version's record index rotated | **0** |

The control is what makes the 17 credible: break the record alignment and the
count collapses to zero, so these are position-corresponding plaintext matches,
not a self-similarity artefact of one key.

The 17 positions are confined to the first four records — the header area:

```text
record 0  blocks 2–6      constant   (the 56-byte constant run spanning 0:2→1:1)
record 1  blocks 0–1      constant
record 2  blocks 0–4, 6   constant; block 5 varies
record 3  blocks 0, 2–4   constant
```

That is **136 bytes**, all within the first 244 bytes of a 10,431-byte image.
Nothing beyond record 3 is invariant. Record 2 is the interesting one: six of its
seven blocks never change across five releases, and one block takes exactly four
distinct values, grouped as

```text
[1.1.0, 1.2.0]  [1.3.0]  [1.4.0]  [1.5.0]
```

a release-varying scalar sitting inside an otherwise frozen record. It is not a
version byte — the versions are encoded separately as `0x11`–`0x15`, and 1.1.0 and
1.2.0 would not share a value if it were.

**The grouping is the record-count grouping.** The five images hold 176, 176, 177,
170 and 171 records, and that partition is *identical*: the two versions sharing a
value are exactly the two with 176 records, and each of the other three has both a
distinct count and a distinct value.

| Version | Records | Record-2 block-5 value |
| --- | ---: | --- |
| 1.1.0 | 176 | A |
| 1.2.0 | 176 | A |
| 1.3.0 | 177 | B |
| 1.4.0 | 170 | C |
| 1.5.0 | 171 | D |

That is consistent with the block encoding the image's own record count or payload
length — an 8-byte field holding a small integer, the remainder padding. If the
field merely took four values with one coincidental pair, the chance that the pair
landed on exactly the two versions sharing a length is about one in ten, so this is
a hypothesis and not an identification: the block cannot be read without the key.

It is a useful hypothesis for the restore route all the same. If the header
declares a length, 1.5.0 declares 171 records and carries exactly 171, with indices
`0..170`, so replaying the file as shipped is internally consistent — which is what
a payload that is supposed to need no rewriting should be.

## CRC gate, extended from two pairs to all ten

The trailer is CRC-16 over `version || index || plaintext` (reflected `0x8005`,
init `0xFFFF`, xorout `0`). Because a CRC is affine and `init`/`xorout` cancel in
a difference, two records with byte-identical data, the same index and different
version bytes have a trailer XOR fixed by the version pair alone — predictable
with no plaintext.

`--self-test` re-derives both known constants from nothing but the polynomial:
`0x11→0x12 = 0x03f0`, `0x13→0x14 = 0x06b0`, and a wrong polynomial (`0x1021`)
gives `0x12c6` instead. It runs before any image is opened, so a broken CRC model
cannot produce a quiet pass.

Applied to every pair:

| Pair | Records with identical data | Trailer matches prediction | Mismatches |
| --- | ---: | ---: | ---: |
| 1.1.0 → 1.2.0 | 26 | **26** | 0 |
| 1.3.0 → 1.4.0 | 6 | **6** | 0 |
| all eight other pairs | 0 | — | 0 |

No counterexample anywhere in the series. The eight empty rows are themselves a
result: outside those two pairs, **not one record survives a release intact** —
consecutive versions rewrite the entire payload, so the series offers no further
plaintext-identity constraints.

## What this says about board compatibility

The container is not organised as a stable hardware description plus
version-specific code. It is a small frozen header followed by wholly
version-specific content.

That bounds the question usefully but does not close it:

- **Bounded.** Any board-revision data that *persists* across releases must live
  in those 136 header bytes. Every other byte of the image changed at least once
  between 1.1.0 and 1.5.0.
- **Not bounded.** A board-specific constant compiled into code — an LED timing
  table, a zone limit — is re-emitted by each build and would change with every
  release while still being board-specific. Invariance cannot see that, so this
  is not a proof that the image is board-independent.

The compatibility question for the restore route is settled by something stronger
than either: **this unit already runs 1.5.0** (`0x15`) on hardware revision 1.1,
and the vendor's own recovery metadata request — which sends *empty* firmware and
hardware version fields — returns this exact file. Replaying it restores the build
the board is already running. See
[the reversion route](../../docs/FIRMWARE_DFU_PROTOCOL.md).

## Files

- `series_invariance.py` → `results.json`. `--self-test` gates the CRC model with
  no images.
- Inventory records size, record count, version byte and SHA-256 per image.

## Reproduce

```bash
cd perf/firmware-version-series-2026-10-17
python3 series_invariance.py --self-test
python3 series_invariance.py ~/.local/state/nanoleaf-tests/<dir>... > results.json
ruff check series_invariance.py && ruff format --check series_invariance.py
```

## Limits

- **No decryption and no key.** Every statement here is about ciphertext
  equality, which under ECB implies plaintext equality; nothing is read.
- The record-2 varying block is known to exist and to take four values. Its
  meaning, and whether it is a timestamp, a build counter or a configuration
  field, is not established.
- Invariance is measured across versions, not across boards. No second hardware
  revision was available, and the firmware bucket denies listing.
- Header sizes are inferred from block positions; no field boundaries inside a
  block are claimed.
- Nothing was run against the device. The running tray holds `/dev/hidraw3`
  throughout; no USB access, probe, loader entry or flash occurred.
