# Nanoleaf NL82K1/NL82K2 device dossier

16 October 2026. Single-page consolidation of everything this project knows about
the physical strip controller, absorbing the prior firmware corpus:

- [FIRMWARE_LATENCY_RESEARCH.md](FIRMWARE_LATENCY_RESEARCH.md)
- [CUSTOM_FIRMWARE_RECOVERY.md](CUSTOM_FIRMWARE_RECOVERY.md)
- [CLOSED_CASE_FIRMWARE_RESEARCH.md](CLOSED_CASE_FIRMWARE_RESEARCH.md)
- [VENDOR_SOFTWARE_REVERSE_ENGINEERING.md](VENDOR_SOFTWARE_REVERSE_ENGINEERING.md)
- [FIRMWARE_MODEL_FOLLOWUP.md](FIRMWARE_MODEL_FOLLOWUP.md)
- [FIRMWARE_ENCODING_FOLLOWUP.md](FIRMWARE_ENCODING_FOLLOWUP.md)
- [WCH_BACKUP_RECOVERY.md](WCH_BACKUP_RECOVERY.md)
- [FIRMWARE_APP_ROUTE.md](FIRMWARE_APP_ROUTE.md)
- [FIRMWARE_CONTAINER_STRUCTURE.md](FIRMWARE_CONTAINER_STRUCTURE.md)
- [FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md)
- [FIRMWARE_READ_PATH.md](FIRMWARE_READ_PATH.md)
- [FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md)

It adds no new device operations, and records one power-cycle observation made by
the operator on 17 October in which no command was sent to the strip. No USB
command, reset, loader entry, erase, write, protection/option change or
electrical experiment produced this document.
The enclosure stays closed and the installed app, calibration and native rollback
bundles are unchanged.

## Status in one line

We can talk to the controller fluently and we hold an official update image, but
**we cannot yet build a custom image and cannot dump the stock one** — so there is
nothing to write. A route back to stock now exists on paper and is verified
offline ([FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md)), but it has never
been exercised and it depends on loader entry documented only from the running
application. Its cheapest entry hypothesis has since been tested and failed: a
power cycle on 17 October returned the unit as the application and never as
`NLUSB-BL`, so a replug is not a route into the loader.

### Flash gate (all four must hold)

| Gate | Requirement | State |
| --- | --- | --- |
| Reversion | A proven, application-independent way back to stock | **Partial** — vendor image and procedure verified offline; app-independent entry unproven, and a power cycle was measured not to enter the loader (17 Oct) |
| Identity | Exact MCU/package and PCB revision | **Open** (CH552 is a lead only) |
| Image | Understood encoding/signature so a custom image is accepted | **Missing** |
| Preservation | Loader and factory/NVS data protected and restorable | **Unknown** |

Until the Reversion gate is satisfied, any write is one-way. That is why this
dossier documents the attack surface but prescribes no flash, and the partial state
above does not change it: an unexercised route is not a reversion path.

## 1. Identity

**Two products share the protocol** (both USB HID, both micro-USB-C on the strip):

| Product | Base/sub | Full model | VID:PID |
| --- | --- | --- | --- |
| PC Screen Mirror Lightstrip | NL82 / K2 | **NL82K2** | `37fa:8202` |
| Pegboard Desk Dock | NL82 / K1 | **NL82K1** | `37fa:8201` |

- Exterior label of this unit reads **NL82K22**, 5 V DC / 2 A. SKU from the signed
  20 May 2025 declaration: **N7601K00-1LS4D** (`SHA256 c95493c2…`, product data
  only — no MCU, board or recovery information).
- Bootloader product name: **`NLUSB-BL`** (recognized by the vendor updater).
- Vendor demo identity `5131:2007`: wiki revision 1 lists the demo as
  `-vid 20785 -pid 8199`, i.e. `0x5131`/`0x2007`, and explicitly calls those
  temporary. Do **not** conflate this with `1a86:fe07` — that is a *different*
  generic monitor-backlight controller (WCH's own vendor ID), not this product.
- **Provenance of the IDs:** the retail VID/PID, `NLUSB-BL` and the demo IDs come
  from the vendor wiki, the vendor updater and our own host traces. Revision 1 of
  the wiki confirms the demo IDs directly; no independent public teardown
  corroborates the retail `37fa:8202` (see §8).

### Reported identity vs. physical claim (a real discrepancy)

| Source | Value |
| --- | --- |
| Runtime query `0x03` (length) and our config | **48 zones** |
| Marketing/launch reporting | **75 individually addressable LEDs** |

The manual 48-zone count remains authoritative for our runtime. Whether the strip
is 48 addressable zones driven from 75 physical LEDs (zones grouping several
emitters), or marketing counts a different length/variant, is **unresolved**. Do
not silently change the zone count; a length readback on the physical unit is the
only cheap disambiguator and it already returns 48.

### Firmware/hardware identity (measured via existing HID transport, under lease)

| Field | Query | Value | Encoding |
| --- | --- | --- | --- |
| Firmware | `0x0A` | `0x15` | high nibble major, low nibble minor → 1.5.0 |
| Hardware | `0x0B` | ASCII `11` | → 1.1.0 |
| Model | `0x0C` | `NL82K2` | 6 ASCII bytes |
| Manufacturer | `0x0D` | ASCII `G` | historical protocol indicator |
| USB `bcdDevice` | descriptor | `1.05` | separate from the firmware query |

## 2. Runtime USB protocol (documented, verified)

The communication protocol is **TLV**: 1 byte type, 2 bytes big-endian length,
then value. Every request is answered by a response whose type is
`0x80 + request`. Full vendor spec: the 8-page PDF in
[docs/reference](reference/README.md) (`SHA256 bcbc16b8…`) and the public
[Confluence page 2615574530](https://nanoleaf.atlassian.net/wiki/spaces/nlapid/pages/2615574530/Nanoleaf+USB+Lightstrip+Communication+Protocol).

### Live public commands

| Op | Direction | Meaning |
| --- | --- | --- |
| `0x01` | set | indicator-LED PWM (historical table) |
| `0x02` | set → `0x82` | zone RGB, variable length, multiple of 3 (R,G,B per zone) |
| `0x03` | get → `0x83` | strip length (zone count) |
| `0x06`/`0x07` | get/set → `0x86`/`0x87` | on/off state |
| `0x08`/`0x09` | get/set → `0x88`/`0x89` | brightness [0,255] |
| `0x0A` | get → `0x8A` | firmware version |
| `0x0C` | get → `0x8C` | model number (6 ASCII) |
| `0x85` | unsolicited event | button press (id | gesture tuples) |

Hub requirements we rely on: `0x02` is only honoured when the device is **On** and
brightness **> 0**. For 48 zones the TLV is `02 00 90` + 144 bytes = 147 bytes,
fragmented into three HID reports of **65 / 65 / 20** bytes, each prefixed with a
leading report ID of zero. The controller **acknowledges every write** and our
transport is serial; the overlap experiment proved it must stay serial.

### USB descriptor surface (read from this unit, 16 October, read-only)

Read from sysfs without taking the device or sending anything:

| Property | Value |
| --- | --- |
| `bcdUSB` / `bcdDevice` | 1.10 / 1.05 |
| `bDeviceClass` | `00` (class defined at interface level) |
| Configurations / interfaces | **1 / 1** |
| Interface | class `03` (HID), subclass `00`, protocol `00`, **2 endpoints** |
| Endpoints | `0x02` interrupt **OUT**, `0x82` interrupt **IN**, both `wMaxPacketSize` **64**, interval 1 |
| `bmAttributes` / `bMaxPower` | `0xA0` (bus-powered, remote wakeup) / 35 → **70 mA** |

HID report descriptor, all 34 bytes:

```text
06 00 ff  Usage Page (vendor-defined 0xFF00)
09 01     Usage (0x01)
a1 01     Collection (Application)
  09 02     Usage (0x02)
  15 00     Logical Minimum (0)
  26 00 ff  Logical Maximum (255)
  75 08     Report Size (8)
  95 40     Report Count (64)
  81 06     Input  (Data, Variable, Relative)   <- one 64-byte input report
  09 02     Usage (0x02)
  15 00     Logical Minimum (0)
  26 00 ff  Logical Maximum (255)
  75 08     Report Size (8)
  95 40     Report Count (64)
  91 06     Output (Data, Variable, Relative)   <- one 64-byte output report
c0        End Collection
```

Three things follow, and they are useful negative results. There is **no Report ID
item** (which is why the host's leading zero byte is the report number and the
usable payload is 64 bytes). There is **no Feature report**, so no feature-report
read path. And there is exactly **one interface and one collection** — no second
interface, no DFU interface, no mass-storage or vendor-specific alternate setting,
and no endpoint the runtime driver does not already use. **In application mode the
host-visible surface is precisely the documented runtime command set.** Nothing
here is a hidden door.

### Historical factory/DFU commands (revision 1 of the wiki, now unpublished)

The vendor wiki revision 1 (18 May 2025) carried a larger command set that later
revisions removed. These are **documented vendor facts, not device-verified** (we
have never sent them), and they are exactly what a "crack" would have to use:

| Op | Meaning | Value |
| --- | --- | --- |
| `0x04` | enter DFU from application | magic `FB D9 F6 DE` |
| `0x70` | erase application flash sector | — |
| `0x71` | firmware block | 61 bytes (see §4) |
| `0x50` | system reset | magic `FB D9 F6 DE` |
| `0x51` | enter aging mode | magic `1C B5 38 72` |
| `0x52` | clear NVS / factory reset | magic `C7 73 A4 63` |

Revision 1 also documents `0x0E` random-number (reply `0x8E`, payload **9** bytes
= 1 error code + 8 random) and `0x0F` raw ADC (reply `0x8F`, payload **2** bytes =
1 error code + 1 ADC value), the latter explicitly **for detecting the lightstrip
current**. Corrected 16 October: the earlier entry listed the random/ADC field
lengths rather than the full reply payload lengths. Command replies are `0x80 + type` throughout, so the reset/aging/NVS replies are `0xD0`/`0xD1`/`0xD2`, and the DFU erase/block replies are `0xF0`/`0xF1`. The `0x0F` current-sense ADC is the one vendor-documented mechanism that could plausibly explain the content-dependent, drive-level-dependent ACK cost in §3 (per-active-zone current protection), but that link is a hypothesis, not measured.

Firmware-block error codes (returned by `0xF0`/`0xF1`): `00` NO_ERROR, `01`
GENERIC, `02` FMT, `03` TYPE, `04` SIZE, `05` **FLASHING_DECRYPT**, `06`
**FLASHING_VERIFY**, `07` FLASHING_WRITE, `08` OVER_SIZE, `09` BLOCK_NUM, `0A`
MAGIC_NUM. The existence of a `DECRYPT` and a `VERIFY` error, plus image entropy
near 7.98 bits/byte, is the strongest evidence that the stock image is
encrypted/signed — and the reason we still cannot author one. The same enum settles
a separate question: every entry concerns format, size, decrypt, verify, write or
blocking, so the loader has **no read either**. See
[FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md), which also shows that the
App-sector erase scope makes the official container usable as a restore payload.

The wiki has **10 revisions** (v1–v9 May–Jun 2025, v10 12 Feb 2026). The DFU and
factory entries exist only in v1–v3; v4–v10 drop them and the linked demo. That is
a documentation change, **not proof the opcodes were removed from silicon**.

## 3. Measured behaviour of this controller

All figures are from the acknowledged operator probes on this physical 48-zone
NL82K2 (firmware `0x15`); they are host-side timings, never optical.

- Host writes for a full 48-zone frame ≈ **3.9–4.0 ms**.
- The reply wait is **content-dependent**, not packet-size dependent:
  - all-black frame → ≈ **3 ms**
  - dim/large frames → ≈ **15–18 ms**
  - a few lit zones → ≈ **6–7 ms**
- Cost tracks the **number of nonzero zones and their drive values**, not the
  position of the last lit zone (indices 0, 24 and 47 cost the same). This points
  at a per-active-zone loop inside the firmware (a 115,200-baud, 3-byte-per-zone
  model fits numerically but is **not a confirmed UART**).
- Short prefix payloads complete faster while omitted zones **keep their previous
  colour** — so the device is double-buffer-ish in effect, but there is no
  per-zone colour readback and no documented presentation boundary.
- Level `0` is off; level `16` emits light (confirmed observation). The earlier
  "dark step at code 16" report was **not reproduced**; no black floor of 15 and
  no 16-code offset is established.
- No throughput win was found: padded/chunk variants were ~1 ms **slower** than the
  plain 65/65/20 framing; ACK-optional streaming does not exist in the protocol.

Consequence for "better firmware": the latency we could plausibly reclaim lives in
the content-dependent device-side work and the missing presentation boundary, not
in the host. But we cannot bound the gain without an optical measurement, and we
have none.

## 4. The update container and what we know of its encoding

Official bucket pattern: `https://nl82k2-firmware.s3.amazonaws.com/VERSION.firmware`
(1.5.0 URL came from the vendor recovery-metadata response; earlier versions were
bounded public-path hypotheses, not vendor recommendations for this unit).

| Version | Bytes | 61-byte records | Data bytes |
| --- | ---: | ---: | ---: |
| 1.1.0 | 10,736 | 176 | 9,856 |
| 1.2.0 | 10,736 | 176 | 9,856 |
| 1.3.0 | 10,797 | 177 | 9,912 |
| 1.4.0 | 10,370 | 170 | 9,520 |
| 1.5.0 | 10,431 | 171 | 9,576 |

Pinned SHA-256:

```text
1.1.0  1ffcf5900dee6ae70f49623fd1ed047b0d923754bc9a4224a99c193a37b71ffa
1.2.0  1a50962b641d9ba8a4c5f5a0c2fb82e55924700b45b030bc020d43e28a5f274c
1.3.0  9a5f84be343e57238c95ca7d6acac1ddf6364bd59c39e646df8519c4e9419518
1.4.0  de7f11f76c9ad8ac6bb6e2595c89d5ce8da39a9ace7155cc4fd6d5e61c99f3a2
1.5.0  05ae98ac932d18fb9bf1579e744401827f9ac068347cdb968426363ec45ef3de
```

Record layout (from wiki revision 1): `version(1) | big-endian block index(2) |
data(56) | CRC-16(2)` = 61 bytes, one record per 64-byte packet. Version byte
`0x15` = 1.5. Data-field entropy ≈ 7.974–7.980 bits/byte.

### Decoding results (all negative or conditional — nothing solved)

- **Checksum not validated — and now explained.** 36 common CRC variants fail. A
  polynomial codeword search over 12 layouts leaves eight non-unique candidates
  (`07b1 07e7 0828 27e4 6000 682d a001 b876`); the equal-data pairs constrain only
  two independent header differences, so `a001`/`b876` are **hypotheses, not
  identities**. These failures are not bad luck: CRC-16 is affine over GF(2), so a
  CRC of the stored bytes would be an affine function of them, and that entire
  class is already excluded (`perf/firmware-models-2026-10-16/whole-affine.json`,
  validated against an arbitrary cross-byte affine positive control). The trailer
  must therefore be the checksum of the **decrypted plaintext**. **Searching for a
  CRC of the stored bytes is closed, not merely unsuccessful.** See
  [FIRMWARE_CONTAINER_STRUCTURE.md](FIRMWARE_CONTAINER_STRUCTURE.md) §3.
- **Checksum solved — 16 October, later the same day.** Differencing byte-identical
  records between firmware versions (legal because the cipher is fixed-key and
  block-independent) gives two plaintext-free constraints on the trailer, and they
  single out **CRC-16 with the reflected `0x8005` polynomial over the 59 plaintext
  bytes `version || index || data`**, stored big-endian. The eight non-unique
  candidates from the earlier codeword search included `a001`; this method is
  sensitive to a different property and picks exactly that one, leaving `b876` and
  the rest behind. It also fixes the plaintext of record 170 (1.5.0):
  **56 zero bytes**, giving a verified known-plaintext block
  `E(00×8) = e9b356fc9fc49889`. That block has eight distinct bytes, so any
  byte-wise substitution or transposition inside the block is excluded. See
  [FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md).
- **Key scope: one fixed key, global and version-independent.** `fe3a08f980cc3a3b`
  occurs exactly 7 times **at the same 7 positions (records 0–1) in all five
  versions**, and the tail constant does the same at the image end, so the version
  byte does not enter the key. Excluding those constants, duplicate ciphertext
  still repeats **across** records far more than within (42/42/55/50/42 vs
  5/3/5/5/5, over 29–37 distinct record pairs, random control 0), so the key is
  global to the image and not per-record or index-derived. This retires
  per-version, per-device and challenge-response key hypotheses, including any
  role for the `0x0E` random-number query.
- **Mode and block size identified.** The data field is encrypted blockwise and
  **position-independently** in 8-byte blocks — ECB-like, with no chaining or
  position-keyed keystream. 517 of 4,837 distinct 8-byte blocks (10.69%) reuse a
  value across *different* sub-positions against a random control of 0/6,090; CBC
  and CTR cannot do that. 56 = 7 × 8 exactly. This rules out a class of modes and
  narrows the cipher to 8-byte-block families.
- **Structural repeats** (identical 8-byte symbols recurring within and across
  records) support investigating a shared deterministic 8-byte block transform.
  They do **not** identify TEA, a cipher, a key, compression or an architecture.
- **Byte-substitution models** (period 1/2/4) contradict both candidate
  polynomials; period-8 is consistent but hugely underdetermined (13,408 of
  16,400 variables ranked, ~2,992 free bits).
- **Shared 64-bit affine block model** fails; **any-affine 59→16-bit map** fails.
- A private finite search of 4,317 candidate byte strings / 48,628 decoder
  representations (DES/3DES/Blowfish/CAST5/IDEA/TEA/XTEA, both directions, output
  permutations, both header orders) found **no** survivor on three interior 1.5.0
  records.
- The uniform eight-byte terminal symbol of 1.5.0 was tested against 5,376
  uniform-tail transform representations: **no** survivor.
- Z3/SAT additions: UNKNOWN/timeout on all stock cases — **inconclusive**, not
  exclusions.

Net: the image is high-entropy and encrypted, with a checksum that **is now
computable**. What still blocks authoring a custom image is the key, not the
checksum, independent of the recovery problem.

Two further exclusions, added 16 October:

- **No simple obfuscation.** Ten byte-level transforms (identity, per-byte bit
  reversal, nibble swap, XOR `0xFF`/`0xAA`, add `0x80`, 16-/32-bit byte swap,
  whole-stream bit reversal, nibble swap + XOR) all leave payload entropy
  unchanged at 7.9784 bits/byte and produce no markers; printable runs after
  transformation sit at the random-data baseline. Standard compression fails
  outright. Because the trailer is **not** an affine function of the stored bytes
  (§ decoding results), a fixed XOR mask or a record-independent stream keystream
  is excluded too — such a mask would have made the trailer affine. The per-record
  mask varies with position, or the cipher is nonlinear.
- **`.firmware` is not a house format.** A sibling product's image, from the
  vendor's own public bucket, is **plaintext**: 8,913,776 bytes carrying a readable
  `MIPS OpenWrt Linux-4.14.195` banner at offset 112, a JFFS2 node magic at 72,517
  and a squashfs `hsqs` superblock at 1,594,276. So the strip's opacity is a
  per-product decision, no sibling product can teach us its scheme, and Nanoleaf
  demonstrably ships unencrypted images when it wants to.

Full evidence: [FIRMWARE_APP_ROUTE.md](FIRMWARE_APP_ROUTE.md).

## 5. Vendor host software (static inspection only)

| Installer | Bytes | SHA-256 |
| --- | ---: | --- |
| Desktop 2.1.0 | 129,237,120 | `c2b9dc2a36d01a042818478dfc1b294ae762117863ea913b0aadab448a37bbcb` |
| Desktop 2.2.4 | 107,684,928 | `7c9d180eac31949c66d032cb042d6b00946fca6f1aaccdacc2f1148a515a6038` |
| Desktop 3.0.1 | — | `93af37b0112188a45bde68ebf1d4bd2e915cfcd3b4f5bd9586fe51420daf1579` |

Never executed/installed/run under Wine; inspected as archive data. Findings:

- The USB path is **write-plus-ACK** (`0x02` → `0x82`), a 30 Hz guarded timer,
  calibration, then GRB TLV in 65/65/20 chunks. **No ACK-skipping streaming mode**
  and no NT queueing was found.
- The updater recognizes `NLUSB-BL`, then `#J` **erases** application flash and
  forwards the prepared 61-byte records. It has **no backup or read-only verify
  step** — so the desktop app is *not* a passive loader-identification tool, and
  launching it against the unit is not a safe probe.
- **The host holds no firmware key.** `#J` slices the downloaded image at 61-byte
  boundaries (`e.subarray(l*61,(l+1)*61)`) and writes each slice verbatim as
  `00 71 00 3D <61 bytes>`, expecting `0xF1` with `reply[4..5] = block index`. There
  is no decode, decrypt, decompress, unpack or checksum step between download and
  device, and neither call site transforms the bytes. The controller performs the
  decoding, so the key exists only on the MCU.
- Extracting this loop also pins the official block opcodes and confirms the
  61-byte framing independently of the wiki: enter DFU `04 00 04 FB D9 F6 DE`,
  erase `00 70 00 00` → `0xF0`, write `00 71 00 3D …` → `0xF1`, reboot
  `00 50 00 04 FB D9 F6 DE` → `0xD0`; 5 attempts per block, 5 s read timeout with
  one re-try. Two false positives surfaced and were discarded on the way: a
  64-bit golden-ratio constant misread as a TEA delta, and an embedded `llhttp`
  HTTP parser misread as a USB engine.
- The calibration DLL uses a 12-hue × 4-saturation table with a neutral path,
  mapping white to drive codes `[255,174,131]` (profile 1/2) and `[255,213,155]`
  (profile 3). Host minimum-channel mapping is `round(240*c/255+15)`, i.e. a black
  frame becomes code 15 at that stage. This is **digital**, not photometric, and is
  deliberately not copied into our app.
- Firmware service: `https://firmware.nanoleaf.me/smartdownload`. A normal
  device-specific request returned **HTTP 404 / `update_status: "none"`** — the
  vendor currently offers this unit no update. The recovery-metadata request
  (empty version fields) returned `required` / `1.5.0` and the S3 URL. Serial
  identifiers are excluded from retained evidence.
- **The authoritative command set is in this repo and now extracted.**
  `docs/reference/NOAD1-...-Protocol-170426-150729.pdf` renders to text, and its
  complete command list is `0x02`/`0x03`/`0x06`/`0x07`/`0x08`/`0x09`/`0x0A`/`0x0C`
  plus the `0x85` button event — **six getters, three setters, one event, and no
  read/dump/peek command at all.** Replies are `0x80 + command`, matching the
  opcode relationship derived independently from the updater. Undocumented but
  working getters `0x0b` and `0x0d` return an ASCII hardware revision and a
  manufacturer byte; neither reads memory. See
  [FIRMWARE_READ_PATH.md](FIRMWARE_READ_PATH.md) §1.
- **Live read-only confirmation (mirroring stopped, nothing written):** the
  `usb_info` probe (`0x0a`, `0x0b`, `0x0d`, `0x06`, `0x08` only) reported
  `NL82K2`, 48 zones, power 1, brightness 16, and **firmware raw `21` = `0x15` =
  1.5.0**. The container's per-record version byte therefore *is* the application
  firmware version the device itself reports — the off-device images and the
  running firmware are tied together directly.
- **Flash must hold plaintext, which makes a flash read decisive.** A CH552 has
  256 B of IRAM and 1 KiB of XRAM against a ~10 KiB container, and 8051 code
  executes from flash in place, so ~10 KiB cannot be decrypted into ~1.25 KiB of
  RAM at boot. The loader must therefore decrypt **while writing**, which means
  flash holds plaintext firmware *and* the flash-resident loader holds the key.
  One successful flash read yields both with no cryptanalysis. No such read is
  documented for the application, and the loader's only observed commands are
  `0x04`/`0x50`/`0x70`/`0x71` — none of them a read.

## 6. Hardware / MCU

- **CH552 (WCH, 8051-family USB MCU) is a lead, not a confirmed part.** Basis: the
  historical vendor demo repo name `nanoleaf/ch552_testing`. No teardown, FCC
  filing, board photo or schematic locating a CH552 on this PCB was found publicly.
- If (and only if) the chip is CH552, the relevant silicon facts are:
  - Flash is **14 KiB** per `ch32-rs/wchisp` device metadata (which carries an
    unresolved `16K or 14K` note), with the bootloader area above the application.
    wchisp records the bootloader entry as **`0xF400`**, not `0x3800`.
  - `GLOBAL_CFG` is a 32-bit configuration register, **not a byte at flash
    `0x3FF8`** as once assumed; ISP tools read it directly. Its verified field
    definitions are tabulated below.
  - **Two corrections to the earlier reading.** First, bit 14 is *not* a lockout:
    the documented meaning of `1` is **boot into the bootloader**, so the name
    invites the opposite reading and the earlier entry did not state the polarity.
    Second, bit 15's wording is genuinely ambiguous — wchisp says `1` is
    "Readable", while the conventional datasheet reading is the reverse — so
    **neither polarity may be relied on** without the datasheet table itself. That
    ambiguity is only resolvable by reading the config word on real silicon.
  - Both `isp55e0` and `ch552tool --print_chip_cfg` read configuration **without
    erasing**, but they need the chip to be reachable in WCH ISP mode first.
    Reaching that mode is a power-on strap (`P3.6`/D+, alt `P1.5`) or a software
    jump from a live application — i.e. a hardware action, not a host one.
  - Protected code is not returned as a raw image by the documented ISP workflow:
    `isp55e0` offers write and compare/verify, `ch552tool` offers `--verify_flash`
    and an explicit read of **data** flash only. A tool's "verify" is not readback.
  - The loader is flash-resident (not immutable ROM); loss of it needs an external
    programmer. The actual board routing is unknown and the USB pins are in the V33
    domain.
- **LED IC / protocol / pinout: unverified.** "Individually addressable" and "5 V"
  are product-level claims. No public source identifies WS2812 / SK6812 / APA102
  or the connector wiring. A WLED/ESP32 replacement is a *replacement* of the
  strip, not a proven controller bypass, and would need the connector and protocol
  established first.

### CH55x configuration fields, if the chip is a CH55x

Verified against
[wchisp CH55x metadata](https://github.com/ch32-rs/wchisp/blob/main/devices/0x11-CH55x.yaml),
which is the strongest source retrieved; the WCH datasheet PDF itself could not be
extracted, so bit 15's polarity remains formally open.

| Bit | Name | Documented meaning |
| --- | --- | --- |
| 15 | `CODE_PROTECT` | `0`: "Forbid code & data protection" · `1`: "Readable" |
| 14 | `NO_BOOT_LOAD` | `0`: boot from `0x0000` application · `1`: boot from the bootloader |
| 13 | `EN_LONG_RESET` | `0`: short reset · `1`: wide reset, +87 ms |

## 7. Recovery: three mechanisms, all still blocked

| Mechanism | What works | Why it does not save us |
| --- | --- | --- |
| Vendor updater (`NLUSB-BL`) | Erases, writes numbered blocks, reboots | Needs the app running to enter DFU; no proven entry when the app is dead; no backup. **Not a key source**: the app writes stored bytes verbatim (§5) |
| WCH factory ISP | Program/verify/erase, data-flash dump | Presence on this board unconfirmed; no code-flash dump; protected parts still need erase |
| Verify-oracle reconstruction | Historically dumped some older loaders via the A6 verify command | Needs reachable loader, known boundary, matching loader revision; the author's Aug 2025 update withdrew optimism for loaders v2.4/v2.5 |

WCH tool reality (as published, none compiled or run here): `wchisp`, `chflasher`,
`librech551`, `chprog`, `isp55e0`, `ch552tool`, hexeguitar's flasher all do
**write + verify + erase**, and some do **data-flash** dump — **none does a general
code-flash dump**. A tool's "verify" is not readback.

## 8. External search results (fresh, this pass)

- **No public teardown, chip ID, custom firmware, dump or firmware RE writeup** for
  NL82K2/NL82K22 exists in indexed sources. Searches for `ch552_testing`,
  `NLUSB-BL` and `37fa:8202` surface nothing. This is a coverage limit, not proof
  of absence (repo history already records exact-origin/archive 404s).
- **Product declaration** for NL82K22 / `N7601K00-1LS4D` exists (20 May 2025,
  5 V/2 A) but is product-only. No FCC ID or readable FCC SDoC was located.
- **Independent drivers** implement the runtime protocol only: a macOS
  [Swift driver](https://github.com/sashusha/nanoleaf) (GRB order, the min-15 map,
  64-byte reports; author notes the code/tests/docs were AI-generated) and this
  project. No Home Assistant/Go/Node integration for the USB HID protocol was
  found. Neither inspects chip, decryption or recovery.
- **No Nu firmware/custom-hardware project** for this strip was found. WLED does
  not support "Nanoleaf" as a family; it needs a standard addressable protocol.

## 9. What "cracking it to flash better firmware" actually requires

> **Do not enumerate or fuzz commands on the live device.** The historical command
> space contains destructive, magic-number-gated entries: `0x04` enters DFU,
> `0x51` enters **aging mode** (`1C B5 38 72`), `0x52` **clears NVS / factory
> resets** (`C7 73 A4 63`), and `0x70` **erases application flash**. A byte scan
> across undocumented command numbers would walk into those. Undocumented probing
> is a bricking risk with no recovery path, not a research method — and it would
> destroy the saved calibration this project is built around.

Ranked by leverage. None of these is authorized today.

1. **An independent reversion path** (highest value, blocks everything else). The
   second candidate route is now partly assembled: the official container is
   verified to be already-valid loader write payloads, and `0x70` is documented as
   erasing only the **App flash sector**, so the vendor's own image and procedure
   form a stock-restore payload that needs no key
   ([FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md)). Still missing: entry to
   that loader when the application cannot run — which a power cycle was measured
   not to provide on 17 October — factory-data preservation, and any measurement
   that the loader survives a failed update. The
   manufacturer-confirmed contract remains the other route; neither is established.
2. **Chip confirmation.** A board photo/teardown, an FCC filing with internals, or
   a manufacturer answer naming the exact MCU/package and loader layout. Without
   this we cannot even choose a toolchain.
3. **The encoder.** A decoder/encoder, a key, or a known-plaintext anchor that
   makes a custom 61-byte record stream the controller accepts. A checksum we can
   compute is the floor; the `ERROR_FLASHING_DECRYPT` code implies encryption
   above that. **The vendor application is not a route to this** — it applies no
   transformation to the image, so the key is only on the MCU
   ([FIRMWARE_APP_ROUTE.md](FIRMWARE_APP_ROUTE.md)).
4. **Preservation.** Memory map and which regions (loader, NVS, factory cal) must
   survive a write, from documentation or from repeatable readable dumps.
5. **A measured target.** Optical screen-to-light timing to prove a firmware change
   would actually help. Host timings alone cannot justify touching firmware.

The strongest genuinely-new leads from this pass: the **exact v1 DFU magic numbers
and opcodes** (already public, now pinned in §2), the **CH552 config-word bit
layout** (`Code_Protect` bit 15 / `No_Boot_Load` bit 14 at `0x3FF8`, §6), and the
**tool matrix** confirming no public code-flash dump exists (§7).

16 October adds one closed route and one sharpened hypothesis, and no new
capability:

- **Closed:** the vendor application as a firmware-key source. The updater writes
  the downloaded image verbatim, so nothing on the host holds the key.
- **Solved, not merely closed:** the checksum. The trailer cannot be a CRC of the
  stored bytes, because CRC-16 is GF(2)-affine and that whole class is excluded; it
  is the CRC of the decrypted plaintext, and it is now identified exactly —
  reflected `0x8005` over `version || index || data`
  ([FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md)).
- **Established:** the key is a single fixed global key, identical for every record
  and every version, in position-independent 8-byte blocks with genuine intra-block
  mixing. One known-plaintext block is verified.
- **Narrowed:** the container is encrypted in 8-byte blocks, position-independently
  (ECB-like), so CBC and CTR are both excluded and the cipher is now a member of
  the 8-byte-block family.
- **Sharpened, still gated under item 1:** because the host writes ciphertext and
  the **controller** decrypts, the controller's flash holds *plaintext* firmware
  and the loader holds the key. A flash readout through the loader would therefore
  yield plaintext with no cryptanalysis at all. But the official protocol documents
  no application-flash readback, and the updater uses only `0x04`, `0x50`, `0x70`
  and `0x71` — no read command appears anywhere in it. Any read command would have
  to be guessed and probed, and loader entry remains prohibited without a proven
  independent recovery route. It is the highest-value open lead and it is not
  actionable yet.

## 10. Evidence and reproduction

Aggregate evidence directories:

- [perf/firmware-research-2026-10-15](../perf/firmware-research-2026-10-15)
- [perf/custom-firmware-2026-10-15](../perf/custom-firmware-2026-10-15)
- [perf/closed-firmware-2026-10-15](../perf/closed-firmware-2026-10-15)
- [perf/deeper-firmware-2026-10-15](../perf/deeper-firmware-2026-10-15)
- [perf/software-reverse-engineering-2026-10-15](../perf/software-reverse-engineering-2026-10-15)
- [perf/firmware-models-2026-10-16](../perf/firmware-models-2026-10-16)
- [perf/loader-backup-2026-10-16](../perf/loader-backup-2026-10-16)
- [perf/firmware-app-route-2026-10-16](../perf/firmware-app-route-2026-10-16)
- [perf/firmware-container-structure-2026-10-16](../perf/firmware-container-structure-2026-10-16)
- [perf/firmware-version-diff-2026-10-16](../perf/firmware-version-diff-2026-10-16)

Read-path determination, the extracted authoritative command set and the live
read-only probe: [FIRMWARE_READ_PATH.md](FIRMWARE_READ_PATH.md).

Offline tools (operator-only, no USB/network/decrypt/write): `firmware_inspect
FILE EXPECTED_SHA256` (record alignment, single version, consecutive indices,
entropy; reports checksum/signature/MCU/recovery/flash-safety as **false**) and
`usb_info` (read-only identity probe, exclusive lease, refuses while the app is
running). Vendor images, installers, keys, serials and proprietary source stay
private and are not committed.

## 11. Guardrails (unchanged)

- **No flash, erase, reset, loader entry, protection/option change, boot-pin
  short, programmer connection or electrical experiment** until an independent,
  application-bypassing reversion path is demonstrated and factory data can be
  preserved.
- No opening the enclosure; no internal photos, pad probing or spare-controller
  purchase requested.
- A stock update file is **not** a full-device backup and is not a compatible
  downgrade target.
- Manual 48-zone count stays authoritative; calibration, acknowledged serial USB
  output, colour correctness and native rollback bundles are untouched.
