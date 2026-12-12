# The loader surface, and the reversion route it enables

17 October 2026. Extends [the read-path assessment](FIRMWARE_READ_PATH.md),
[the vendor-application route](FIRMWARE_APP_ROUTE.md) and
[the key-scope and checksum result](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md).

## Conclusion

**The reversion route is now assembled and mechanically verified offline, and it
needs no key.** The vendor publishes no read of any kind, but it does publish an
erase scoped to the *App flash sector*, and the official containers turn out to be
already-valid loader write payloads. A restore to stock is therefore the vendor's
own bytes sent by the vendor's own procedure — verified for all five images in
[the evidence directory](../perf/firmware-dfu-protocol-2026-10-17/README.md).

Three preconditions remain unverified, and the decisive one is unchanged: DFU
entry is documented **only** as an application command, so the route has not been
shown to work when the application cannot run — and its cheapest app-independent
hypothesis, that a power cycle enters the loader, has now been measured not to
hold.

**This does not open the firmware.** A restore replays ciphertext the vendor
already encrypted; authoring anything new would require encrypting it, which needs
the key. The conclusion of
[the read-path assessment](FIRMWARE_READ_PATH.md) stands, now with its last open
caveat closed: the loader's documented surface contains no read either.

Two documentation defects are corrected here. [FIRMWARE_READ_PATH.md](FIRMWARE_READ_PATH.md)
described the vendor's historical specification as inaccessible and the loader's
command set as unknown; both were already recorded in
[the device dossier](DEVICE_DOSSIER.md), and the bodies are retrievable (see §1).
The inconsistency was between documents written at different times, not between
findings.

No USB transaction, loader entry, DFU entry, reset, erase, write or device-mode
change produced this document, and nothing here was obtained by sending a command
to the device. The one device operation it records is a power cycle performed by
the operator on 17 October, in which the strip received nothing (see §4).

## 1. The specification is retrievable

The page bodies are served by the Confluence REST API; the page-view URL is not:

```text
https://nanoleaf.atlassian.net/wiki/rest/api/content/2615574530?version=N&expand=body.storage
```

Revisions 1–3 (18–20 May 2025) carry the DFU section; revision 4 deletes it. Body
hashes and the retrieval recipe are recorded in
[the evidence directory](../perf/firmware-dfu-protocol-2026-10-17/README.md).

Two points about provenance govern how much weight the table carries:

- The vendor's space holds six pages, and only this one concerns the product, so
  the retrieved table is the *complete* published documentation for it.
- The PDF already in [docs/reference](reference/README.md) is the older 2017
  revision and contains no `0x04`, `0x50`, `0x70` or `0x71` row at all — the
  original reason the loader looked undocumented.

Authenticity is supported independently: every application field in the table
that can be checked against the live device agrees with it — TLV framing, reply
opcode `0x80 + T`, the version byte's nibble decoding, the six-character model
string, the reported zone count.

## 2. What the loader's surface actually contains

Loader (DFU) mode, complete as published:

| Step | T | L | V |
| --- | --- | --- | --- |
| Switch the device from App to DFU mode | `0x04` | 4 | magic `FB D9 F6 DE` |
| Reply | `0x84` | 1 | error code |
| Erase the **App flash sector** | `0x70` | 0 | — |
| Erase reply | `0xF0` | 1 | error code |
| Write block | `0x71` | 61 | version (1) + block number (2, BE) + data (56) + CRC-16 (2, BE) |
| Write reply | `0xF1` | 3 | error code + current block number |

The reply's error enumeration is the loader's own inventory of its operations:

```text
NO_ERROR = 0x00   ERROR_FMT = 0x02                ERROR_FLASHING_DECRYPT   = 0x05
ERROR_GENERIC = 0x01   ERROR_TYPE = 0x03          ERROR_FLASHING_VERIFY    = 0x06
ERROR_SIZE = 0x04                                 ERROR_FLASHING_WRITE     = 0x07
ERROR_FLASHING_OVER_SIZE = 0x08   ERROR_FLASHING_BLOCK_NUM = 0x09
ERROR_FLASHING_MAGIC_NUM = 0x0A
```

The enum was already recorded in [the dossier](DEVICE_DOSSIER.md). What that entry
did not state is the conclusion it supports: **every listed error concerns format,
type, size, decrypt, verify, write, over-size, block ordering or a magic number.
There is no read error because there is no read**, in either mode. Together with
the application table, whose every getter returns one documented field — a zone
count, a boolean, a brightness byte, a version byte, a hardware version, a
six-character model string, one manufacturer character, eight random bytes or one
ADC byte — and none of which returns memory, the vendor's complete published
protocol has no command that returns flash contents. That was the last place a read
could have hidden.

Three consequences:

- **`ERROR_FLASHING_DECRYPT = 0x05`** is the vendor's own confirmation that the
  loader decrypts. Flash holds plaintext firmware, and the code holding the key is
  flash-resident beside it, so a flash readout would yield both with no
  cryptanalysis — which is exactly why it is the only route left.
- **`0x70` is scoped to the App flash sector.** The loader is a separate region
  and cannot be in its scope; if it were, the vendor's own erase-then-write flow
  would destroy the program performing the write.
- **"This data will only be written to flash if the CRC-16 passes"**, with
  `ERROR_FLASHING_VERIFY` separate, means the loader decrypts, checks a plaintext
  CRC, writes, then verifies. That is a decryption oracle with typed failures — and
  it is useless for key recovery: a wrong key randomises all 56 bytes, so the CRC
  passes with probability `2^-16` regardless of what was guessed.

## 3. The specification confirms the format we derived blind

The container structure in [the key-scope result](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md)
was derived from the five images with no documentation: 61-byte records,
contiguous big-endian block numbers, a 56-byte data field, and a CRC-16 reflected
`0x8005` with the trailer big-endian. The vendor's field description is the same
layout with the same trailer endianness and coverage; it does not name the
polynomial, which our difference-based identification supplies.

Two checks land now that did not before:

- The version encoding is confirmed across five independent files rather than
  asserted from one: `0x11`→1.1.0, `0x12`→1.2.0, `0x13`→1.3.0, `0x14`→1.4.0,
  `0x15`→1.5.0 under high-nibble-major decoding, each matching its own filename.
- The CRC is computed over *unencrypted* firmware bytes. A CRC over the stored
  bytes was excluded exhaustively across 12 layouts, and the recovered polynomial
  reproduces the observed trailer difference constants `0x03f0` and `0x06b0` on the
  plaintext reading. The loader must decrypt before it can check anything.

## 4. The reversion route

Because the updater sends each stored 61-byte record verbatim as a `0x71` payload,
the official container is not merely *compatible* with a restore — it **is** the
restore payload. Nothing has to be built, and no key is involved.

```text
1. send 04 00 04 FB D9 F6 DE        device re-enumerates as NLUSB-BL
2. send 00 70 00 00                 erases the App flash sector
3. send 00 71 00 3D <61 bytes> ×171 replay the SHA-256-pinned 1.5.0 container
4. send 00 50 00 04 FB D9 F6 DE     system reset into the restored application
```

Step 3 is verified mechanically rather than argued:
[`replayable_blocks.py`](../perf/firmware-dfu-protocol-2026-10-17/replayable_blocks.py)
confirms for all five official images that each file is a whole number of 61-byte
records, carries one version byte matching its filename, and has every block number
equal to its position — so the replay needs no index rewriting. All five private
copies match their published SHA-256 pins.

This is why a restore is possible where custom firmware is not: it replays
ciphertext the vendor already encrypted.

### What it does not yet satisfy

| Requirement | State | Note |
| --- | --- | --- |
| A way back to stock using the vendor's own image | **Verified offline** | pinned container, vendor procedure, no key needed, payload shape proven |
| Payload is the right one for this board | **Argued, not measured** | The unit already runs 1.5.0 on hardware 1.1 and the empty-version metadata request returns this file; the series also has no persistent board-description region (below) |
| Erase scoped away from the loader | **Documented** | `0x70` erases the App flash sector |
| The loader survives a failed update | **Inferred, unverified** | required for the vendor's own flow to work at all |
| Entry when the application cannot run | **Open — decisive** | DFU entry is documented *only* as application command `0x04`; no button, pin, power-cycle or timeout is documented, and a power cycle was measured on 17 October and does not enter the loader (see below) |
| Factory/NVS preservation | **Open** | App-sector scope is consistent with NVS surviving, but the serial number's location is unknown |
| Mid-write interruption | **Vendor-warned risk** | Nanoleaf warns an interrupted update may leave the device "unresponsive or unusable", and publishes no recovery for it — see below |

### The payload is the least of the risks

The five-image series was re-examined as a five-way comparison rather than the
pairwise diffs of 16 October
([evidence](../perf/firmware-version-series-2026-10-17/README.md)). Under ECB with
one fixed key, identical ciphertext at the same position means identical plaintext,
so a position identical in all five versions is a byte range that survived every
release.

Only **17 of 1,190** sub-block positions are invariant — **1.43%** — and all of
them sit inside records 0–3, within the first 244 bytes of the image. No record
survives intact across all five versions, 166 of 170 change in every sub-block,
and the alignment-broken control collapses to zero. Record 2 is nearly frozen —
six of its seven blocks — apart from one block taking four distinct values, grouped
`[1.1.0, 1.2.0] [1.3.0] [1.4.0] [1.5.0]`. That grouping is exactly the record-count
grouping (176, 176, 177, 170, 171), consistent with an image-length field in the
header; if so, 1.5.0 declares 171 records and carries 171 blocks indexed `0..170`,
so replaying the file as shipped is internally self-consistent.

Two consequences, and one limit on them. There is no persistent board-description
region beyond that 136-byte header, so "the wrong image for this revision" is not
plausible as a *data* mismatch. But a board-specific constant compiled into code is
re-emitted by every build and would not appear invariant, so this is not proof of
board independence either.

What settles the payload question is stronger than the images. **The unit already
runs 1.5.0 on hardware revision 1.1**, and the recovery metadata request — which
sends empty firmware *and* hardware version fields — returns this exact file. The
replay restores the build the board is already running. The residual risk in this
route is therefore concentrated in interruption and in entry, not in the payload.

**Entering the loader is safe while the application is intact**, which is what
makes `0x04` usable at all; what nothing documents is how to enter it once the
application is not. That test has now been run, and it failed.

### The power-cycle test, and what it does not prove

Run on 17 October 2026 on this unit. The operator unplugged and replugged the strip
while a kernel USB capture and a 1 Hz sysfs poll were running; **no command was
sent to the device**. The unit returned as the application:

| Time (+10:30) | Kernel record |
| --- | --- |
| 09:27:04 | `usb 3-1: USB disconnect, device number 2` |
| 09:27:15 | `new full-speed USB device number 3` → `idVendor=37fa idProduct=8202 bcdDevice=1.05` → `Product: PC Screen Mirror LS` → HID bound as `hidraw3` |

Exactly one enumeration occurred, quiet for 90 s afterwards. The kernel is the
strong instrument here: every USB enumeration on every port logs a `new … USB
device` line, so `NLUSB-BL` appearing under any VID, PID or name would have been
recorded. The capture was proven live beforehand — the poller had already logged
`state=|PC Screen Mirror LS` — and it recorded the disconnect itself, so it saw the
power cycle rather than only a later state. Evidence:
[`boot-chain-observation.json`](../perf/firmware-dfu-protocol-2026-10-17/boot-chain-observation.json).

The honest scope of that result is narrower than "the loader is unreachable". A
boot shim at the reset vector that validated the application before handing off
would pass through to the app in the healthy case and fall through to the loader
only when the app were invalid — and it would produce exactly the single
enumeration observed. Telling that design apart from "no entry at all" requires
damaging the application, which is the gated action itself. So the decisive row
stays open.

What the result *does* change is the risk, and in the unfavourable direction. The
attractive recovery story was: brick it, replug it, get the loader back. That story
is now unsupported, and no other documented mechanism — strap, button, timeout,
specific USB condition — exists. Read alone, the line above about entry being safe
while the application is intact implied a cheap escape hatch that this measurement
shows does not exist.

### The vendor publishes no recovery procedure

Nanoleaf's desktop-pairing guidance carries a standing warning, reproduced on the
article for this product:

> "Do not unplug or power off your Nanoleaf device while a firmware update is in
> progress. Interrupting the update may cause the device to become unresponsive
> or unusable."

Sources: [Pairing — Nanoleaf App — Desktop & PC Screen Mirror Lightstrip](https://support.nanoleaf.me/hc/en-us/articles/38143333095316-Pairing-Nanoleaf-App-Desktop-PC-Screen-Mirror-Lighstrip)
and [Pairing — Nanoleaf App — Desktop](https://support.nanoleaf.me/hc/en-us/articles/33036154567700-Pairing-Nanoleaf-App-Desktop)
(repeats it for all desktop devices).

What matters is the absence beside it. Nanoleaf's support material describes **no**
recovery for a device left unresponsive by an interrupted update: it does not say
the device recovers on its own after reconnecting power, does not say it re-enters
an update mode, offers no restore tool, and does not say the device must be
replaced. For this product it never mentions a bootloader, DFU mode or `NLUSB-BL`
at all; the one DFU reference on the site is a 2023 Canvas panel release note about
panels getting stuck in DFU mode, which does not concern this strip.

That silence is evidence, not proof. The warning is generic across Nanoleaf's
desktop products, so it is not a statement about this controller's boot chain, and
an absent recovery article is not proof one does not exist internally. But a vendor
that possessed an application-independent recovery path would normally document it
for exactly the failure it warns users about producing — and this one does not.
That is consistent with, and mildly strengthens, the existing conclusion above:
entry depends on the running application.

## 5. Why the firmware is still not reachable from the host

Four independent barriers, each established separately:

1. **Application protocol.** No read — now confirmed against the vendor's complete
   published table, not only the abbreviated PDF, and the assessment is stated
   rather than left implicit.
2. **Loader protocol.** No read, per the loader's own error inventory.
3. **Host software.** No key. The updater is a transport: it slices and forwards,
   with no decode, decrypt, decompress, unpack or checksum-construction step at
   either call site.
4. **Offline cryptanalysis.** Not solvable from these files. The affine class is
   excluded by the recovered CRC (fails at equation 1,042 with rank 1,040); a fixed
   XOR mask or record-independent keystream is excluded by the same constraint,
   because the trailer would then have been affine; and the constraint budget is
   `16 × 858 ≈ 13.7 kbit` against roughly `383 kbit` of plaintext entropy — short by
   more than an order of magnitude.

What remains is an *undocumented* opcode. Every privileged command the vendor does
document requires a 32-bit magic, so a hidden one would not be reachable by guessing
either — and probing that space risks the App sector with only the unverified route
above as a net, exactly as
[the dossier's warning](DEVICE_DOSSIER.md) already states.

## 6. What would change this

In descending order of value:

1. ~~**A power-cycle observation.**~~ **Done, 17 October: negative.** A replug
   returns the application and never `NLUSB-BL`, so a power cycle is not an entry
   route. What remains for application-independent entry is a boot shim that
   validates the application (untestable without damaging it) or an undocumented
   strap or condition — both need hardware or manufacturer information.
2. **Any demonstrated loader entry with a broken application**, which would satisfy
   this project's guardrail outright and make the reversion route a plan rather than
   a hypothesis.
3. **Manufacturer confirmation** of the exact MCU, memory map and factory-data
   location — the only path to closing the factory-preservation row.
4. **Physical access** — an external programmer or chip-level read of the CH55x code
   flash. This is now the *only* route to the firmware contents; it requires opening
   the enclosure and remains conditional on read protection.

## Reproduction

```bash
cd perf/firmware-dfu-protocol-2026-10-17
python3 replayable_blocks.py --self-test
python3 replayable_blocks.py ~/.local/state/nanoleaf-tests/<dir>
ruff check replayable_blocks.py
```

Committed evidence: `replayable-blocks.json` — structure, counts and hashes only;
no vendor bytes, no keys, no serial numbers, no page text.

## Limits

- No loader entry, DFU entry, reset, erase, write, decryption or device-mode change
  occurred. The container replay was verified offline, not performed.
- The 17 October power-cycle observation was a physical replug by the operator. No
  command was sent and no HID report was written during it. Health afterwards was
  verified by a read-only identity round-trip the same day: the `usb_info` probe
  answered with model `NL82K2`, firmware `0x15` = 1.5.0, hardware `11`,
  manufacturer `G`, 48 reported zones and the original power 1 / brightness 16.
- The trailer is a CRC over decrypted data and remains **unverified**; the evidence
  reports `trailer_verified: false` rather than inferring it.
- The error enumeration proves no *documented* read exists. It is not a proof that
  no opcode exists at all.
- The replay check validates shape and hash, not device acceptance. Acceptance,
  loader survival and factory-data preservation are untested, and the loader's
  survival is an inference from the vendor's own flow rather than a measurement.
- `0x0F`'s current-sense ADC remains an untested hypothesis for the
  content-dependent ACK cost recorded in the dossier; nothing here measures it.
