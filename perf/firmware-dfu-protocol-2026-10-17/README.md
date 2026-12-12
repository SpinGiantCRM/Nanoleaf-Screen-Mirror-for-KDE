# DFU protocol retrieval and container replayability (17 October 2026)

Extends [docs/FIRMWARE_DFU_PROTOCOL.md](../../docs/FIRMWARE_DFU_PROTOCOL.md),
[vendor software reverse engineering](../../docs/VENDOR_SOFTWARE_REVERSE_ENGINEERING.md)
and [the firmware-app route](../firmware-app-route-2026-10-16/README.md).

Two questions, both offline:

1. **Is there a read command anywhere in the vendor's own protocol?** The earlier
   passes could not retrieve the full Confluence specification and had to leave
   the loader's command set unknown. It is retrievable, and it is now retrieved.
2. **Are the official containers directly replayable to the loader?** If they
   are, a reversion route needs no key and no image construction.

No USB transaction — no command of any kind — produced this directory, and there
was no loader entry, DFU entry, reset, erase, write or device-mode change. It does
record one device observation (§4): a power cycle performed by the operator, in
which nothing was sent to the strip.

## 1. Retrieving the historical specification

The page bodies are served by the Confluence REST API, which the page-view URL is
not:

```text
https://nanoleaf.atlassian.net/wiki/rest/api/content/2615574530?version=N&expand=body.storage
```

Revisions 1–3 (18–20 May 2025) contain the DFU section; revision 4 onwards
deletes it. The retrievals used here:

| Revision | Date (UTC) | Storage body SHA-256 |
| --- | --- | --- |
| 1 | 2025-05-18T14:23:16.998Z | `b7314d627c94993d5ade2bd65a41b97d6d277026a5ecb7b1c9f4e016a93eb306` |
| 2 | 2025-05-18T14:24:15.197Z | `d090108fe43f7713aef6201301d1c6910979c50968ad9b9b280fc0b786239ac6` |
| 3 | 2025-05-20T13:40:42.582Z | `212841731303ff6764954b06e340a55a0fb8064c7a696be944148c7965542a52` |

The DFU rows and the error enumeration are identical in all three. Only these
hashes, the structural field layout and the protocol constants are recorded
here — no vendor page text is redistributed.

The whole vendor space is six pages
(`/wiki/rest/api/space/NOAD1/content?limit=200`); only `2615574530` concerns this
product, so the retrieved table is the complete published documentation for it.
The PDF in [docs/reference](../../docs/reference/README.md) is the *older,
abbreviated* 2017 revision: it contains no `0x04`, `0x50`, `0x70` or `0x71` row
and no DFU material at all.

## 2. The loader surface contains no read

Documented DFU commands, verbatim in structure:

| Step | T (1 byte) | L (2 bytes BE) | V |
| --- | --- | --- | --- |
| Switch the device from App to DFU mode | `0x04` | 4 | magic `FB D9 F6 DE` |
| Reply | `0x84` | 1 | error code |
| In DFU mode: erase the **App flash sector** | `0x70` | 0 | — |
| Reply | `0xF0` | 1 | error code |
| In DFU mode: send new firmware | `0x71` | 61 | 1 byte version + 2 bytes block number + 56 bytes data + 2 bytes CRC-16 |
| Reply | `0xF1` | 3 | error code + current block number |

The reply's error enumeration is the strongest evidence about what the loader can
do, because it is the loader's own list of its operations:

```text
NO_ERROR                 = 0x00    ERROR_FLASHING_DECRYPT   = 0x05
ERROR_GENERIC            = 0x01    ERROR_FLASHING_VERIFY    = 0x06
ERROR_FMT                = 0x02    ERROR_FLASHING_WRITE     = 0x07
ERROR_TYPE               = 0x03    ERROR_FLASHING_OVER_SIZE = 0x08
ERROR_SIZE               = 0x04    ERROR_FLASHING_BLOCK_NUM = 0x09
                                   ERROR_FLASHING_MAGIC_NUM = 0x0A
```

Every entry concerns format, type, size, decrypt, verify, write, over-size, block
ordering or a magic number. **There is no read error because there is no read.**
Combined with the application table — which also has none — the vendor's complete
published protocol, in both modes, contains no command that returns flash
contents.

Two consequences worth stating plainly:

- `ERROR_FLASHING_DECRYPT = 0x05` confirms from the vendor's own text that the
  loader decrypts. Flash therefore holds plaintext, and a flash readout would
  yield plaintext firmware plus the key that decrypts it.
- `0x70` is documented as erasing the **App flash sector**, not the whole device.
  The loader is a separate region and is not in the erase's scope.

## 3. The containers are already the loader's wire format

The vendor updater slices a downloaded image at 61-byte boundaries and sends each
slice verbatim as `00 71 00 3D <61 bytes>`. Nothing is re-encoded, so the stored
container is already the loader's own payload format — which is what makes a
reversion route possible **without any key**.

`replayable_blocks.py` checks that mechanically. Committed output:
`replayable-blocks.json` (structure, counts and hashes only — no vendor bytes;
the longest hex run in the file is a 64-character SHA-256).

```bash
python3 replayable_blocks.py --self-test
python3 replayable_blocks.py ~/.local/state/nanoleaf-tests/<dir>
```

| Image | Records | Version byte | Block numbers 0..n-1 | Pinned hash | Write reports | Data bytes |
| --- | ---: | --- | --- | --- | ---: | ---: |
| 1.1.0 | 176 | `0x11` → 1.1.0 | yes | yes | 176 | 9,856 |
| 1.2.0 | 176 | `0x12` → 1.2.0 | yes | yes | 176 | 9,856 |
| 1.3.0 | 177 | `0x13` → 1.3.0 | yes | yes | 177 | 9,912 |
| 1.4.0 | 170 | `0x14` → 1.4.0 | yes | yes | 170 | 9,520 |
| 1.5.0 | 171 | `0x15` → 1.5.0 | yes | yes | 171 | 9,576 |

All five private copies match their published SHA-256 pins, each file carries one
version byte consistent with its own filename under the vendor's high-nibble-major
decoding, and every record's big-endian block number equals its position in the
file — so a replay needs **no index rewriting**. Each record reconstructs to a
65-byte report of report ID `0x00`, opcode `0x71`, length `0x003D` and the record.

Self-test controls (7, all passing): a well-formed generated image is accepted;
an empty image, a non-record-aligned image, an oversize image, a wrong block
number and a mixed-version image are each rejected, and the first mismatching
block is reported.

## 4. Power-cycle observation (17 October, on the device)

The one device operation in this directory, and it sent no command. The operator
physically unplugged and replugged the strip while a kernel USB capture and a 1 Hz
sysfs poll were running. Result: **the device returned as the application and never
as `NLUSB-BL`**, so a power cycle does not enter the vendor loader on a healthy
unit, not even transiently.

| Time (+10:30) | Kernel record |
| --- | --- |
| 09:27:04 | `usb 3-1: USB disconnect, device number 2` |
| 09:27:15 | `new full-speed USB device number 3` → `idVendor=37fa idProduct=8202 bcdDevice=1.05` → `Product: PC Screen Mirror LS` → HID interface bound as `hidraw3` |

Exactly one enumeration occurred, in a quiet window of 90 s afterwards. The kernel
is the authoritative instrument here: every USB enumeration on every port logs a
`new … USB device` line, so a loader appearing under any VID, PID or product string
would have been recorded. The capture was proven live before the event (the poller
had already logged `state=|PC Screen Mirror LS`) and it recorded the disconnect
itself, so it demonstrably saw the power cycle rather than only a later state.
Raw private logs are not committed (they contain serial identifiers); the sanitized
record is [`boot-chain-observation.json`](boot-chain-observation.json).

What it establishes, and what it does not, matters more than the result:

- **Establishes:** power-up of a healthy unit enumerates the application only, and
  a replug is therefore not a route into the loader for a healthy unit.
- **Does not establish:** the damaged-application case. A boot shim at the reset
  vector that validated the application before handing off would pass through to
  the app here and fall through to the loader only when the app were invalid —
  producing exactly the single enumeration seen. Distinguishing that design from
  "no loader entry at all" requires damaging the application, which is the gated
  action itself. No documented strap, button, timeout or USB condition exists
  either.

So the conservative reading is the correct one, and it points the opposite way from
a rescue: the most attractive recovery hypothesis — replug a wedged unit to get the
loader back — is **not supported**. Loader entry is now known to be *less*
recoverable than previously assumed, not more, because the cheap escape hatch does
not exist. The loader-entry prohibition therefore stands on stronger evidence than
it did before this measurement.

## What this does and does not establish

**Establishes**

- The vendor's complete published protocol for this product is retrievable, and in
  neither mode does it document any read of flash contents.
- `0x70` erases the App flash sector only, so the loader is outside its scope.
- The official containers are structurally replayable as loader write payloads
  with no key, no decryption and no re-encoding.

**Does not establish**

- That the trailer is valid. It is a CRC-16 over *decrypted* data, so it cannot be
  checked without the key; the tool reports `trailer_verified: false` and never
  infers it.
- That a reversion would succeed. The loader's survival of the erase, entry when
  the application cannot run, factory/NVS preservation and mid-write interruption
  behaviour are all still unverified, and §4 removes the cheapest hypothesis for
  application-independent entry — see the gate table in
  [the write-up](../../docs/FIRMWARE_DFU_PROTOCOL.md).
- Anything about undocumented opcodes. The absence of a read from the published
  table is not proof that no opcode exists; every privileged command the vendor
  does document is gated behind a 32-bit magic word, which is consistent with
  hidden ones being equally unreachable by guessing.
