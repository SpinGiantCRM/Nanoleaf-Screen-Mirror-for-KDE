# Full-frame USB transaction budget

16 October 2026. Decomposition of the measured ~21 ms 48-zone transaction. This
is **analysis of already-recorded evidence**, not new hardware work: no USB
command, no capture, no firmware operation, no configuration change.

## Inputs

- `perf/usb-positions-2026-10-16/summary.json` - 512 acknowledged full-length
  commands varying how many zones are lit, at two raw neutral codes.
- `perf/ack-path-2026-10-16/summary.json` - 960 acknowledged full frames
  comparing host submission paths, pacing, brightness and packet shapes.

`ack_budget_model.py` reads only those two files and prints `results.json`. It
has no device adapter, opens no socket and needs no hardware.

## The budget for one 48-zone full-strip frame (raw neutral code 64)

| Component | Median | Share |
| --- | ---: | ---: |
| Host writes (3 HID reports) | 3.968 ms | 18.9% |
| Controller ACK | 17.030 ms | 81.1% |
| **Total transaction** | **20.998 ms** | 100% |

The controller ACK splits into a fixed per-transaction floor plus per-zone work:

| Component | Value |
| --- | ---: |
| ACK floor (an all-black 48-zone frame still costs this) | 3.024 ms |
| Per active zone above the first | 0.307 ms |
| LED output for 47 active zones | 14.443 ms |

## The per-zone rate

| Quantity | Value |
| --- | ---: |
| 3 bytes at 115200 baud, 8N1 | **260.4 us** |
| Measured per-zone, raw code 8 | 257.8 us |
| Measured per-zone, raw code 64 | 298.0 us |
| WS2812-class one-wire per zone | 30 us |
| Measured / WS2812-class (code 64) | 9.93x |

The code-8 per-zone cost is within 1% of "three bytes at 115200 baud". That is a
striking numerical match and it is the reason the controller is ~10x slower per
zone than ordinary addressable-LED signalling.

**It is a match to a transfer rate, not a chip identification.** Two observations
argue against reading it as a fixed-length serial frame:

- The cost is value-dependent: 257.8 us/zone at code 8 against 298.0 us/zone at
  code 64. A fixed 3-byte frame would be value-independent.
- The earlier levels run shows a step at value 16 (about 15.03 ms total at code 15
  against 17.04 ms at code 16), which a fixed-rate link does not explain.

So the honest statement is: **the controller spends roughly 260-300 us per active
zone, which is 3 bytes at ~115200 baud or an equivalent software path, and it is
about 10x more than a WS2812-class strip would need.** Whether that is a hardware
link rate or firmware work is not determined by host timings.

## Limits

- Medians of a bounded sample on one unit, one firmware (0x15) and one hardware
  revision (ASCII 11). Not extrapolated to other units, versions or the NL82K1.
- These are host observations. They do not establish when the LEDs emit light,
  so the transaction time is an upper bound on visible latency, not a
  measurement of it.
- The baud equivalence is arithmetic on the measured rate, not a measurement of
  any bus.

Reproduce with:

```bash
python3 ack_budget_model.py > results.json
```

Ruff passes on the script.
