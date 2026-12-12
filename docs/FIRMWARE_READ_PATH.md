# Is there a path to the firmware contents?

2026-10-16. Determines whether the host can obtain the strip's firmware, and
records what each candidate path actually exposes. Extends
[the key scope result](FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md) and
[the device dossier](DEVICE_DOSSIER.md). Extended by
[the loader surface and reversion route](FIRMWARE_DFU_PROTOCOL.md), which closes
the caveats below about the loader's command set.

## Conclusion

**Over the interfaces the host has, no.** The application firmware exposes no read
of any kind, the host software holds no key material, and the encrypted container
is not solvable from the data available to the host — that last point is an
information shortfall, not a matter of effort.

**One route would give everything immediately, and it is a flash read.** The
controller decrypts the container, and it cannot do so at runtime (see §4), so its
flash holds **plaintext** firmware *and* the loader code that contains the key. A
single successful flash read would yield both. No such read is documented for the
application, and the only place one could exist is the loader — which is not
reachable without loader entry, and loader entry is prohibited because no
independent recovery route exists.

Live device work in this pass was **read-only identity queries only**. No DFU
entry, no reset, no erase, no write, no program, no loader entry, no
protection/option change, no pin strap. No command was sent that is not in the
vendor's own published command set.

## 1. The authoritative command set

The vendor's own specification is present in this repository and was extracted
with `pdftotext`:
[NOAD1-Nanoleaf USB Lightstrip Communication Protocol](../docs/reference/NOAD1-Nanoleaf%20USB%20Lightstrip%20Communication%20Protocol-170426-150729.pdf).

Its complete command list, verbatim in structure:

| Command | Direction | Response | Purpose |
| --- | --- | --- | --- |
| `0x02` | set | `0x82` [error] | Set RGB per zone (the frame the app streams) |
| `0x03` | get | `0x83` [error][length] | Number of zones |
| `0x06` | get | `0x86` [error][state] | On/off state |
| `0x07` | set | `0x87` [error] | Set on/off state |
| `0x08` | get | `0x88` [error][brightness] | Brightness |
| `0x09` | set | `0x89` [error] | Set brightness |
| `0x0A` | get | `0x8A` [error][version] | Firmware version (4 MSB major, 4 LSB minor) |
| `0x0C` | get | `0x8C` [error][6B ASCII] | Model number, e.g. `NL82K2` |
| `0x85` | event | — | Unsolicited button press, device → PC |

Diagnostic replies are suffixed `0x80 + command`, which independently matches the
opcode relationship derived from the vendor updater (`0x71` → `0xF1`).

**There is no read, dump, peek or memory command in the application's protocol.**
Six getters, three setters, one event — that is the entire surface. The "Get"
verbs return single documented fields: a zone count, a boolean, a brightness byte,
a version byte, a six-character model string.

## 2. Live confirmation

`usb_info`, the project's read-only identity probe, was run against the device
with mirroring stopped:

```json
{"model":"NL82K2","firmware_raw":[21],"firmware_major":1,"firmware_minor":5,
 "manual_zones":48,"reported_zones_diagnostic_only":48,
 "controller_power":1,"controller_brightness":16,
 "hardware_ascii":"11","manufacturer_ascii":"G","read_only":true}
```

It sends only `0x0a`, `0x0b`, `0x0d`, `0x06` and `0x08` — all getters — and
changes nothing.

One result matters beyond identification: **the device reports firmware `21` =
`0x15` = 1.5.0**, and the container I analysed for 1.5.0 carries version byte
`0x15` on every record. The container's version byte is therefore exactly the
application firmware version the device itself reports — the off-device image and
the running firmware are tied together directly.

## 3. Why the host cannot solve it from what it has

Three independent facts, each established separately:

1. **No key on the host.** The vendor updater slices the downloaded image at
   61-byte boundaries and writes each slice verbatim as `00 71 00 3D <61 bytes>`
   with no decode, decrypt, decompress, unpack or checksum step at either call
   site. The controller does the decoding.
2. **No inverse in the data.** The container is ECB-like 8-byte-block encryption
   under one fixed key, and the transformation is genuinely nonlinear: the
   affine class is excluded with a validated cross-byte affine positive control,
   a byte-wise substitution or transposition is excluded because
   `E(0⁶⁴) = e9b356fc9fc49889` has eight distinct bytes, and a byte-position
   distribution sweep finds no skew (mean top-byte share 0.022–0.024 against
   0.0039 uniform — chance). So it is a real mixing cipher, not obfuscation.
3. **The constraints are far smaller than the unknowns.** The recovered CRC gives
   16 bits per record. Across all five images that is roughly `16 × 858 ≈ 13.7
   kbit` of linear constraint on a plaintext of roughly `47,880 bytes ≈ 383
   kbit`, and a single known plaintext block. The system is underdetermined by
   more than an order of magnitude. This does not improve with more analysis of
   the same files.

A rigorous statement: the key is absent from every byte the host can read. No
amount of further work on these files can recover it, because it is not there.

## 4. Why a flash read would be decisive — and where it would have to come from

The controller must have **plaintext** firmware in flash, not ciphertext:

- A CH552 has 256 bytes of IRAM and 1 KiB of XRAM. The container is ~10 KiB.
- 8051 code executes from flash directly, so the firmware must already be
  executable at the address the CPU fetches from.
- Decrypting ~10 KiB into ~1.25 KiB of RAM at boot is impossible.

So the decryption must happen **while the loader writes the image**, which means
flash holds plaintext code — and the loader, which holds the key, is flash-resident
too. One flash read yields the plaintext firmware and the key together, with no
cryptanalysis at all. That is why this remains the highest-value lead.

Where could such a read come from?

- **Application mode: nowhere.** §1 and §2 close it — the protocol has no read.
- **The vendor loader (`NLUSB-BL`):** the only commands observed in the vendor's
  own updater are `0x04` (enter DFU), `0x50` (reboot), `0x70` (erase) and `0x71`
  (write block). No read appears anywhere in it. Any read command would have to be
  guessed, and guessing inside a command space that contains `0x04` (DFU), `0x51`
  (aging mode), `0x52` (clear NVS) and `0x70` (erase) risks an unrecoverable
  brick. Note also that `0x70` erases with an *empty* payload, so a
  "send it with no payload, it'll be rejected" sweep is not safe. Its published
  surface is now recorded in full in
  [FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md): `0x70`, `0x71` and an error
  enumeration covering format, size, decrypt, verify, write and blocking — with no
  read.
- **The factory ROM ISP (`4348:55e0`):** per the tool matrix, no general
  code-flash read exists — the tools do write, verify and erase, plus a *data*
  flash dump. It also requires a power-on pin strap (`P3.6`/D+ or `P1.5`), i.e. a
  physical action.

## 5. What this means

The honest boundary: **the firmware cannot be obtained over USB in application
mode, and cannot be derived from the files the host can read.** It is not
"physically impossible" in the abstract — a flash read or a physical MCU access
would do it — but both routes are exactly what this project's guardrails
prohibit until an independent, application-bypassing recovery route is
demonstrated. That route is now documented and verified offline but unexercised
([FIRMWARE_DFU_PROTOCOL.md](FIRMWARE_DFU_PROTOCOL.md)), so this assessment stands.

## Limits

- No loader entry, no DFU, no erase, no write, no reset, no option-byte change, no
  programmer connection, no pin strap. Nothing destructive was attempted.
- The loader's *published* command set is known — `0x70`, `0x71` and the error
  enumeration — and contains no read. Undocumented opcodes cannot be ruled out.
- The ROM ISP's behaviour on this board is not established — the MCU model is still
  an inference from the vendor's example repository, not a teardown.
- No public dump, teardown, decryption or `NLUSB-BL` reference exists in indexed
  sources; that is a search result, not proof of absence.
- The historical Confluence revisions are retrievable through the REST API; the
  page-view URL is what fails. A command outside the published tables cannot be
  strictly ruled out.
