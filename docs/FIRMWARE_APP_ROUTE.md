# Firmware via the vendor application: a closed route

2026-10-16. Extends [vendor software reverse engineering](VENDOR_SOFTWARE_REVERSE_ENGINEERING.md)
and [controller firmware and latency research](FIRMWARE_LATENCY_RESEARCH.md).

## Conclusion

**Cracking the vendor's Windows application cannot yield the controller's
firmware encryption.** The application contains no firmware crypto at all. It
downloads the stored image and writes its 61-byte blocks to the controller
**verbatim**; the controller performs any decoding. The key therefore exists only
on the MCU, and no host-side artefact holds it.

This closes one of the three remaining routes to the ~20 ms floor. The other two —
manufacturer disclosure and device-side cryptanalysis — are unchanged and still
gated.

No firmware, device mode, power, brightness or saved configuration was changed.
The application was never executed. No vendor code, image bytes, serial number or
key is committed.

## Why this was worth testing

The owner's reasoning was sound: the official application demonstrably performs
firmware updates, so an offline analysis of it might be easier than attacking the
hardware. It is also the *only* remaining host-side artefact in the path, so
"the host has no key" needed to be established by reading the updater rather than
inferred from a keyword absence. The prior report could say the host "forwards
prepared records"
([here](VENDOR_SOFTWARE_REVERSE_ENGINEERING.md)); it could not yet say the host
applies *no transformation*.

## The finding

The shipped updater's flash loop slices the downloaded image at 61-byte boundaries
and writes each slice straight into the HID report. The listing below is the loop
**reformatted for reading** — whitespace added, `INFO`/`ERROR` log calls elided into
comments, `5e3` written as `5000`. Every value, command byte, comparison and
control-flow branch is as shipped:

```text
let u = Math.floor(e.length / 61);
for (let l = 0; l < u; l++) {
  let p = e.subarray(l * 61, (l + 1) * 61);
  for (let f = 1; f <= 5; f++) {
    await s.write([0, 113, 0, 61, ...p]);
    let m = await s.read(5000);
    let h = ((m?.[4] ?? 0) << 8) | (m?.[5] ?? 0);
    if (m?.[0] !== 241) { /* invalid response    */ }
    else if (m?.[3] !== 0) { /* unsuccessful      */ }
    else if (h !== l) { /* wrong block index    */ }
    else { d = !0; break; }
  }
}
```

`e` is the byte array of the downloaded file. Nothing sits between download and
device: no decode, decrypt, decompress, unpack, checksum construction, padding or
re-encoding. Both call sites are identical — the normal update path passes the
response bytes directly, and the DFU-mode recovery path does the same.

That is the whole argument. If the host sent plaintext, the host would have to
hold the key. It sends the stored bytes unchanged, so it holds nothing.

### The official block protocol

Extracted alongside the loop. This is the vendor updater's own behaviour, which is
stronger evidence for the DFU path than the historical specification, and it
corroborates the 61-byte framing measured offline from the container.

| Step | Host report payload | Expected reply |
| --- | --- | --- |
| Enter DFU | `04 00 04 FB D9 F6 DE` | device re-enumerates as `NLUSB-BL` |
| Erase flash | `00 70 00 00` | `reply[0] = 0xF0`, `reply[3] = 0` |
| Write block `N` | `00 71 00 3D <61 bytes>` | `reply[0] = 0xF1`, `reply[3] = 0`, `reply[4..5] = N` |
| Reboot | `00 50 00 04 FB D9 F6 DE` | `reply[0] = 0xD0`, `reply[3] = 0` |

The reply opcode is the command OR `0x80`, matching the correlation the host
driver already uses. `0x3D` is the payload length 61, giving a 65-byte report of
report ID plus 64 bytes. `FB D9 F6 DE` is a shared magic word. Outgoing data is
chunked into 64-byte pieces with a leading report ID of zero.

Two distinct retry mechanisms, which should not be conflated: **block writes** get
up to 5 attempts each, every one awaiting a reply within a 5,000 ms read, while the
separate single-report helper used for the DFU-entry and reboot reports re-sends
**once** after a 1,000 ms wait. Firmware availability is re-checked every 720
minutes.

### No host firmware crypto

Across the full 6.6 MB shipped bundle and the 38 MB extracted JavaScript, `xtea`
and `decipher` appear **zero** times and `decrypt` appears 9 and 2 times
respectively — all in bundled third-party dependencies (`node-stream-zip`'s
`ZipCrypto.decrypt` and a salted stream helper), none on a firmware path.

The bundle does contain AES, which is the false lead worth naming: it is the
**Nanoleaf OpenAPI Wi-Fi session** scheme, a publicly documented construction of
`SHA1("AES-NL-OPENAPI-KEY\0" || shared_key)` and `SHA1("AES-NL-OPENAPI-IV\0" ||
shared_key)` driving AES-128-CTR, with `aes-256-cbc`/`-gcm`/`-ctr` accepted by the
OpenAPI client. It has no relationship to the USB strip.

### Two false positives found and discarded

Both are the kind of result that would otherwise have been reported as a
breakthrough. They are recorded so they are not re-chased.

**A TEA delta that is not TEA.** The vendor's `screen-mirror` module contains four
instances of `B9 79 37 9E`, TEA's 32-bit delta. In every instance it is the low
half of the 64-bit golden-ratio constant `0x9E3779B97F4A7C15` (xxHash/splitmix64),
preceded by `15 7C 4A 7F`. An explicit exclusion now reports **zero bare 32-bit
deltas**, and none of the eight inspected vendor native modules contains any of
the other scanned constants (AES s-box head, AES rcon, MD5/SHA initialisation
words) in bare form. That is a bounded result and not a general proof — the same
bundle does contain AES, for the OpenAPI session described above.

**A "USB engine" that is an HTTP parser.** A valid 54,013-byte WebAssembly module
is embedded in the bundle. Its 40 exports are all `llhttp_*` and its 8 imports are
llhttp's HTTP parser callbacks: it is `llhttp`. Its HTTP reason-phrase strings were
what first made it look device-related. Not a firmware path.

## The container is genuinely opaque

Five official images are all exactly 61-byte aligned, indexed consecutively from
zero, carry one version byte (`0x15` for this unit's 1.5.0), and have payload
entropy 7.974–7.980 bits/byte. Ten simple transforms — identity, per-byte bit
reversal, nibble swap, XOR `0xFF`/`0xAA`, add `0x80`, 16- and 32-bit byte swap,
whole-stream bit reversal, nibble swap + XOR — all leave entropy unchanged at
7.9784 and produce no markers. Standard compression fails outright, and printable
runs after transformation sit at the random-data baseline rather than showing
structure.

This sharpens the earlier negative evidence. The trailer was already shown not to
be an affine function of the stored bytes
([here](VENDOR_SOFTWARE_REVERSE_ENGINEERING.md)). A fixed XOR mask, or any stream
cipher with a record-independent keystream, *would* have produced an affine
trailer, because the mask is constant and CRC is affine. It did not. So either the
per-record mask varies with the record index or the cipher is nonlinear — consistent
with a block cipher, though still not an identification of one.

### `.firmware` is not a house format

A sibling product's image, from the vendor's own public bucket, is **plaintext**:
8,913,776 bytes carrying a readable `MIPS OpenWrt Linux-4.14.195` banner at offset
112, a JFFS2 node magic at 72,517 and a squashfs superblock (`hsqs`) at 1,594,276 —
a raw flash image of a Wi-Fi-class controller, shipped unencrypted. The strip's
container has no signature of any kind and only 17 short printable runs, longest 9
characters.

So `.firmware` opacity is a **per-product** decision, and no sibling product can
teach us the strip's scheme. It also shows Nanoleaf ships unencrypted images where
it chooses to; the strip is deliberately not one of those.

## What this changes

The three remaining routes to the ~20 ms floor, and their status after this pass:

1. **Manufacturer disclosure.** Unchanged. The enquiry is delivered; no monitored
   channel exists.
2. **Application cryptanalysis.** **Now closed.** No host artefact holds the key.
3. **Device-side cryptanalysis or readout.** Unchanged and gated.

One consequence of the finding is worth stating precisely, because it sharpens
route 3 rather than opening it. Since the host writes ciphertext and the
**controller decrypts**, the controller's flash holds *plaintext* firmware and the
bootloader holds the key. A flash readout through the loader would therefore yield
plaintext directly, with no cryptanalysis. The official protocol documents no
application-flash readback, and the updater uses only commands `0x04`, `0x50`,
`0x70` and `0x71` — no read command appears anywhere in it. Any read command would
have to be guessed and probed, and entering the loader is explicitly prohibited
without an established independent recovery route and preserved factory data.
The reversion half of that gate has since moved: the vendor's erase is scoped to
the **App flash sector**, and the official container is verified to be
already-valid loader write payloads, so a stock restore needs no key
([FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md)). Entry with a broken
application remains unproven, so this stays a hypothesis and not a plan.

The practical summary is unchanged from the previous report, but for a firmer
reason: the host is done, and everything left is on the far side of the
controller's own boundary.

## Reproduction

```bash
cd perf/firmware-app-route-2026-10-16
python3 vendor_artifact_scan.py container <images-dir> > container.json
python3 vendor_artifact_scan.py artifacts <vendor-native-dir> > artifacts.json
python3 vendor_artifact_scan.py compare 6.5.1.firmware 1.5.0.firmware > cross_product.json
ruff check vendor_artifact_scan.py
```

Evidence, method and limits: [perf/firmware-app-route-2026-10-16](../perf/firmware-app-route-2026-10-16/README.md).

## Limits

- Static analysis of one official package plus two public sibling images. The
  application was never executed, installed or run under Wine.
- No cipher, key or MCU is identified. The claim is narrower and sufficient: the
  key is not on the host.
- The constant scan is bounded. It establishes the absence of the specific
  constants it searches for, across the eight modules inspected, which is exactly
  what the "not TEA" conclusion rests on. It is not a general proof that no vendor
  module contains cryptography — the AES OpenAPI scheme in the bundle is a
  counter-example to any such stronger claim.
- No device-specific firmware-availability request was made in this pass, and the
  earlier result — no update offered for this unit — still stands.
- This is not a supported Linux updater and implies no change to flashing,
  DFU entry or firmware modification. None occurred.
