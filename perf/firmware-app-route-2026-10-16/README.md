# Vendor application: the firmware-app route (16 October 2026)

Extends [docs/FIRMWARE_APP_ROUTE.md](../../docs/FIRMWARE_APP_ROUTE.md). This
directory holds the aggregate evidence for one specific question, raised by the
project owner: *the vendor's Windows application performs firmware updates, so is
cracking the application an easier route to the controller's firmware encryption
than attacking the hardware?*

**Answer: no.** The application applies no transformation of any kind to the
firmware image. It is a transport. The decryption happens on the controller, so
the key material is not present on the host in any form. The route is closed, not
merely unexplored.

No vendor code, firmware bytes, serial numbers or keys are committed here. Only
aggregate numbers and structural signatures are. Nothing in this directory
performs USB, network or device operations.

## Script

`vendor_artifact_scan.py` — standard library only, three bounded modes.

```bash
python3 vendor_artifact_scan.py container <dir-or-file>...   # 61-byte record framing + transforms
python3 vendor_artifact_scan.py artifacts <dir-or-file>...   # crypto constants in native modules
python3 vendor_artifact_scan.py compare   <image>...         # structural signature vs. a sibling product
```

A path that does not exist is a hard error. An empty result must not be
indistinguishable from a clean scan, because that would silently weaken the
evidence — that behaviour was added after a mistyped path produced a clean-looking
empty result during this investigation.

## 1. The application's flash loop writes the file verbatim

The decisive evidence is the DFU write loop in the shipped 3.0.1 bundle. The listing
below is that loop **reformatted for reading** — whitespace added, the `INFO`/`ERROR`
log calls elided into comments, and `5e3` written as `5000`. Every value, command
byte, comparison and control-flow branch is as shipped. The bundle is minified, so
quoting it literally would be unreadable and would redistribute vendor source; the
finding is the behaviour, which the reformatting preserves exactly.

```text
let u = Math.floor(e.length / 61);
for (let l = 0; l < u; l++) {
  let p = e.subarray(l * 61, (l + 1) * 61);
  for (let f = 1; f <= 5; f++) {
    await s.write([0, 113, 0, 61, ...p]);
    let m = await s.read(5000);
    let h = ((m?.[4] ?? 0) << 8) | (m?.[5] ?? 0);
    if (m?.[0] !== 241) {  /* invalid response  */ }
    else if (m?.[3] !== 0) { /* unsuccessful    */ }
    else if (h !== l) {     /* wrong block index */ }
    else { d = !0; break; }
  }
}
```

`e` is the byte array of the **downloaded** image. Each 61-byte slice is passed
straight into the HID report. There is no decode, decrypt, decompress, unpack,
checksum construction, padding or re-encoding step between download and device.
Both call sites behave identically: the normal update path passes
`new Uint8Array(response.data)` directly, and the DFU-mode recovery path does the
same after downloading the advertised location.

Therefore the controller receives exactly the bytes stored in the container. The
entity that understands those bytes is the **bootloader on the MCU**, and the key
lives there. No amount of host-application analysis can produce it.

### The official block protocol, as implemented

Extracted alongside the loop. This is the official updater's own behaviour, which
is stronger evidence for our DFU understanding than the historical specification.

| Step | Host report payload | Expected reply |
| --- | --- | --- |
| Enter DFU | `04 00 04 FB D9 F6 DE` | device re-enumerates as `NLUSB-BL` |
| Erase flash | `00 70 00 00` | `reply[0] = 0xF0`, `reply[3] = 0` |
| Write block `N` | `00 71 00 3D <61 bytes>` | `reply[0] = 0xF1`, `reply[3] = 0`, `reply[4..5] = N` |
| Reboot | `00 50 00 04 FB D9 F6 DE` | `reply[0] = 0xD0`, `reply[3] = 0` |

- **Reply opcode is the command OR `0x80`**: `0x70 → 0xF0`, `0x71 → 0xF1`,
  `0x50 → 0xD0`. This matches the correlation the host driver already uses.
- `0x3D` in the write report is the decimal 61 payload length, matching the
  slice size — the official path frames the image as **61-byte blocks**, the same
  framing measured offline from the container.
- `FB D9 F6 DE` is a shared magic word used by both the DFU-entry and the
  reboot report.
- Outgoing data is chunked into 64-byte pieces, each prefixed with a leading
  report ID of `0x00`.
- Block writes: up to **5 attempts per block**, each awaiting a reply within a
  **5,000 ms** read.
- The DFU-entry and reboot reports (sent through a separate request helper): one
  automatic re-send after a **1,000 ms** wait if no reply arrives.
- Firmware availability is re-checked every **720 minutes**.

These are two distinct retry mechanisms and should not be conflated: the block
loop retries five times, while the single-report helper re-sends once.

## 2. No host-side firmware crypto exists

Searched the full 6.6 MB shipped bundle and the 38 MB extracted JavaScript set:

| Term | Full bundle | All extracted chunks |
| --- | ---: | ---: |
| `decrypt` | 9 | 2 |
| `decipher` | 0 | 0 |
| `xtea` | 0 | 0 |
| `createDecipher` | 1 | 1 |
| `createCipher` | 4 | 4 |

The `decrypt`/`createDecipher` hits resolve to bundled third-party dependencies —
`node-stream-zip`'s `ZipCrypto.decrypt` and a salted stream helper — not to any
firmware path. The `createCipher` hits resolve to the **Nanoleaf OpenAPI Wi-Fi
session**, which is a separate, publicly documented scheme:

```text
key = SHA1("AES-NL-OPENAPI-KEY\0" || shared_key)[0..16]
iv  = SHA1("AES-NL-OPENAPI-IV\0"  || shared_key)[0..16]
AES-128-CTR
```

That is cloud/Wi-Fi panel session encryption derived from a Diffie-Hellman shared
key (`AES-128-CTR`, `aes-256-cbc`/`-gcm`/`-ctr` accepted by the OpenAPI client,
`pbkdf2Sync(..., 1e4, 32, "sha512")` for a local credential store). **It has no
relationship to the USB strip firmware.** Finding AES in the bundle is a false
lead and is recorded here so it is not re-chased.

## 3. Corrections to two tempting false positives

Both were investigated and disproven during this pass. They are recorded because
each is exactly the kind of finding that would otherwise be reported as a
breakthrough.

**Not TEA.** The vendor's `screen-mirror` native module has 4 occurrences of the
byte pattern `B9 79 37 9E`. That is TEA's 32-bit delta constant — but in every
instance it is the low half of the 64-bit golden-ratio constant
`0x9E3779B97F4A7C15` (used by xxHash/splitmix64), preceded by `15 7C 4A 7F`. The
scan now excludes that case explicitly and reports **0 bare 32-bit deltas**. Across
all 8 inspected vendor native modules, none of the scanned constants (TEA/XTEA
delta, AES s-box head, AES rcon, MD5/SHA initialisation words) is present in bare
form.

This is a bounded check, not a general proof: the same bundle does contain AES, for
the OpenAPI Wi-Fi session described above. The claim is only that no firmware
cryptography exists on the host path.

**Not a USB engine.** A valid 54,013-byte WebAssembly module is embedded in the
bundle. Its 40 exports are all `llhttp_*` and its 8 imports are llhttp's eight
HTTP parser callbacks: it is **`llhttp`**, an HTTP request/response parser, and its
strings are HTTP reason phrases. It is unrelated to USB or firmware.

## 4. The container is genuinely opaque

`container.json`, five official images:

| Image | Bytes | Records | 61-byte aligned | Indices 0..n | Version byte | Payload entropy |
| --- | ---: | ---: | --- | --- | --- | ---: |
| 1.1.0 | 10,736 | 176 | yes | yes | `0x11` | 7.9802 |
| 1.2.0 | 10,736 | 176 | yes | yes | `0x12` | 7.9784 |
| 1.3.0 | 10,797 | 177 | yes | yes | `0x13` | 7.9773 |
| 1.4.0 | 10,370 | 170 | yes | yes | `0x14` | 7.9741 |
| 1.5.0 | 10,431 | 171 | yes | yes | `0x15` | 7.9784 |

Ten simple transforms of the payload (identity, per-byte bit reversal, nibble
swap, XOR `0xFF`/`0xAA`, add `0x80`, 16- and 32-bit byte swap, whole-stream bit
reversal, nibble swap + XOR) all leave entropy unchanged at 7.9784 bits/byte and
produce no markers. Printable runs after transformation are 8–23 over ~10 KB,
which is at the random-data baseline (≈19 expected for 6-character runs in 10 KB
of uniform bytes) rather than evidence of structure. Standard compression
(zlib/gzip/bz2/lzma/xz/lz4/zstd) fails outright.

Combined with the earlier finding that the trailer is **not** an affine function
of the stored bytes, this also excludes a fixed XOR mask or a stream cipher with a
record-independent keystream: under a fixed mask the trailer would be an affine
function of the stored bytes and would have passed that test. It did not, so the
per-record mask varies or the cipher is nonlinear — consistent with, but not proof
of, a block cipher.

## 5. `.firmware` is not a house format

`cross_product.json`. A sibling product's image, obtained from the vendor's own
public bucket, is **plaintext**:

| Image | Bytes | Entropy | Printable runs | Longest run | Signatures |
| --- | ---: | ---: | ---: | ---: | --- |
| Shapes/Elements `6.5.1.firmware` | 8,913,776 | 7.9405 | 14,254 | 207 | `MIPS OpenWrt` @112, `Linux-` @125, JFFS2 magic @72,517, squashfs `hsqs` @1,594,276 |
| PC Screen Mirror strip `1.5.0.firmware` | 10,431 | 7.9276 | 17 | 9 | none |

The sibling image carries a readable `MIPS OpenWrt Linux-4.14.195` kernel banner,
a JFFS2 node magic and a squashfs superblock — it is a raw flash image of a
Wi-Fi-class controller, shipped without encryption. The strip's container has no
signature of any kind and only 17 short printable runs (longest 9 characters).

Two consequences. First, `.firmware` being opaque is a **per-product** decision,
not a Nanoleaf container format, so no sibling product can teach us the strip's
scheme. Second, Nanoleaf plainly has the capability and the choice to ship
unencrypted images where it wants to; the strip is deliberately not one of them.

## Reproduction

Private inputs are the official installers, their extracted archives, the five
stored images and the two public sibling images. They are not redistributable and
are not in this repository.

```bash
# 61-byte framing, entropy and the transform sweep
python3 vendor_artifact_scan.py container <path-to>/images > container.json

# cryptographic constants in the vendor's native modules
python3 vendor_artifact_scan.py artifacts <path-to>/vendor-native > artifacts.json

# structural contrast: sibling plaintext image vs. strip container
python3 vendor_artifact_scan.py compare 6.5.1.firmware 1.5.0.firmware > cross_product.json

ruff check vendor_artifact_scan.py
```

## What this does not establish

- It does not identify the cipher, the key or the MCU. It establishes only that
  the key is **not on the host**.
- It is static analysis of one official package plus public sibling images. The
  application was never executed, installed or run under Wine.
- The availability API fields are read from the client; no new device-specific
  request was made in this pass.
- No flashing, no DFU entry, no device-mode change and no firmware modification
  was performed or is implied.
