# Known-plaintext key search (17 October 2026)

Extends [the key scope and checksum result](../../docs/FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md)
and [the wider finite cipher search](../firmware-models-2026-10-16/README.md).

**No device, USB, network or file-writing operation is involved. Nothing was sent
to the controller; this directory is pure computation plus the five private images
already held for validation.**

## The gap this closes

[FIRMWARE_MODEL_FOLLOWUP.md](../../docs/FIRMWARE_MODEL_FOLLOWUP.md) records a
48,628-candidate finite search over DES/3DES, Blowfish, CAST5, IDEA and 32-cycle
TEA/XTEA. Its candidate **keys were derived from the image bytes** — the previous
union plus 15 initial-data-field candidates. It never tested **human-chosen keys**:
the ASCII literals, product names, magic numbers and lazy constants that a
developer actually types into a loader's source. That is a different class, and
the verified anchor makes it cheap to test.

## The filter

`docs/FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md` §3 establishes, with an expected
false-positive count of 0.12 over a 4096-combination sweep:

```text
E_k(00 00 00 00 00 00 00 00) = e9 b3 56 fc 9f c4 98 89
```

The zero plaintext is what makes a blind sweep tractable: the input words are
`(0, 0)` in *every* byte order, so one cipher call plus eight serialisation
comparisons covers all layout conventions — no re-encryption per layout.

## Tools

| Tool | Role |
| --- | --- |
| `key_search.py` | Standard library only. Dictionary and compound-pair key generation, TEA/XTEA at 8/16/32/64 cycles, anchor filter, then CRC validation of any hit against the real containers. Optional library pass for 3DES/DES/Blowfish if `cryptography` happens to be installed (it is **not** a dependency). |
| `key_sweep.c` | Exhaustive sweep of structured key spaces at C speed with OpenMP. Build: `cc -O2 -fopenmp -o key_sweep key_sweep.c`. The binary is not committed. |

Both tools **gate on a self-test**: a negative is only reportable if the controls
pass first, so a broken cipher cannot masquerade as a negative result.

## Results

### Dictionary and compound-pair keys — negative

```text
dictionary keys: 17765
variants per key: 128
anchor hits: 0
library pass hits: 0
```

17,765 keys × 128 variants = **2,273,920 anchor tests, 0 hits**, plus the same keys
through 3DES/DES (8/16/24-byte) and Blowfish (16/24-byte), also 0.

Covered key-source classes: vendor/product vocabulary with case, padding and
repetition variants; **two-word compounds** of 43 parts (which a single-word
dictionary cannot reach); the protocol's own magic numbers `fbd9f6de`, `1cb53872`,
`c773a463`, `51312007`, `37fa8202`; the vendor's documented crypto/host literals
(`AES-NL-OPENAPI-KEY`, `nl82k2-firmware`, `smartdownload`); weak constants; and
every 256 single-byte repeat.

### Structured sweep — negative, exhaustive over the stated space

| Family | Key shape | Keys swept | Hits |
| --- | --- | ---: | ---: |
| `rep` | `(X, X, X, X)` | 4,294,967,296 | **0** |
| `w0` | `(X, 0, 0, 0)` | 4,294,967,296 | **0** |
| `w1` | `(0, X, 0, 0)` | 4,294,967,296 | **0** |
| `w2` | `(0, 0, X, 0)` | 4,294,967,296 | **0** |
| `w3` | `(0, 0, 0, X)` | 4,294,967,296 | **0** |

**21,474,836,480 keys** swept, each through four cipher calls (TEA encrypt, TEA
decrypt, XTEA encrypt, XTEA decrypt at 32 cycles) and eight serialisations =
**85,899,345,920 cipher evaluations**, **0 hits**. About 145 s per family on 16
threads.

Why these shapes: an author writing a four-word key array very commonly fills one
word and zeroes the rest, or repeats one 32-bit constant. The `rep` family also
covers **every 1-, 2- and 4-byte ASCII pattern repeated to 16 bytes**, because
those are exactly the keys whose four words are equal.

Full numbers: [`results.json`](results.json).

## Controls

- TEA is checked against the published primary-source vector — zero key, zero
  plaintext, 32 cycles = `41ea3a0a94baa940`
  ([Lockstone, *Test Vectors for TEA and XTEA*](https://www.cix.co.uk/~klockstone/teavect.htm)) —
  in **both** the Python and the C implementation.
- Encrypt/decrypt round trips at 8, 16, 32 and 64 cycles.
- XTEA carries a hand-derived zero-block signature: with `v0 = v1 = 0` and
  `sum = 0`, the first half-step reduces to `key[0]` exactly.
- Positive control: a planted key is found by the **same matcher the sweep uses**,
  uniquely, and reported with its layout (`tea/E`, `BB`).
- Negative control: an arbitrary anchor yields no hits over the same bounded range.

The self-test itself caught two real defects during development — a hand-derived
TEA first-round assertion that was wrong, and an XXTEA round structure that failed
its own round trip. Both were fixed or removed rather than asserted away.

## Reproduction

```bash
cd perf/firmware-key-search-2026-10-17

python3 key_search.py --self-test
python3 key_search.py --images ~/.local/state/nanoleaf-tests/<images-dir>

cc -O2 -fopenmp -o key_sweep key_sweep.c
./key_sweep --self-test
OMP_NUM_THREADS=16 ./key_sweep rep 32   # or w0|w1|w2|w3
```

`--images` re-validates any anchor hit by decrypting real records and checking
their CRC-16/MODBUS trailers — a `2^-16` filter per record, `2^-48` over three
interior records — so a hit is never trusted on a single block.

## Limits

- **This is not a cryptanalytic result.** The exhaustive part covers `5 × 2^32`
  keys, which is `2^-96` of the 2^128 space. It tests plausible *authoring
  habits*, not the key space. A general 128-bit key remains untestable here.
- **XXTEA is a real gap.** It is deliberately not implemented: no primary-source
  vector was located and every reconstructed round failed its own round-trip test,
  which means the round structure was wrong. A wrong XXTEA would have reported a
  false negative *while claiming coverage*, so it was removed and the gap recorded
  instead. XXTEA is the most common TEA-family choice in Chinese CH55x projects,
  so this matters and should be closed before the class is considered exhausted.
- **CAST5 and IDEA were only ever tested with image-derived keys.** The library
  pass here covered 3DES/DES and Blowfish, so the ASCII-key class for CAST5 and
  IDEA is still open. Both are far less likely than TEA/XTEA/XXTEA at this block
  size, but they are not closed.
- Cycle counts other than 32 were tested only for the *dictionary* class, not in
  the exhaustive sweep.
- Nothing here touches the read path. The firmware still is not reachable from the
  host, the key still lives only where the controller can read it, and loader entry
  remains gated behind the reversion requirement in
  [the device dossier](../../docs/DEVICE_DOSSIER.md) §11.
