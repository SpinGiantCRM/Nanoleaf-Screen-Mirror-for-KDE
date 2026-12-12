# Dither phase versus shortened-prefix selection

16 October 2026. Offline model for the defect fixed in this change, and the
expected effect. **Nothing here touched the device**: no USB command, reset,
loader entry, erase, write or configuration change. All targets are generated.

## The defect

The shipped shortened output ([SHORT_UPDATES.md](../../docs/SHORT_UPDATES.md))
selects the transmitted prefix by comparing the **dithered** frame with the last
acknowledged dithered frame. Because `pipeline::quantize` advances the eight-phase
noise on every acknowledged update, a *static* target produces different bytes
each update. The trailing zone whose dithered byte moved is usually near the end
of the strip, so an unchanged image was still sent as a long frame.

Live read-only `--status` on the running service is consistent with this: the
"cached" (unchanged-source) window had `usb_ms` p50 **19.94 ms** while the
fresh-frame window had **20.99 ms** - i.e. an unchanged image cost almost the same
as a changed one. `omitted_unchanged_zones` averaged only **10.6 of 48** per
shortened packet.

## Method

`dither_prefix_model.py` (standard library only) mirrors
`pipeline::quantize`, `quantize_acknowledged`, `quantize_stable` and
`Updates::length` exactly, including `round_ties_even`, the `rgb == [0,0,0]`
early return and the per-channel `x <= 0 -> 0` rule. For each generated static
target it computes the transmitted prefix over 64 updates under both bases:

- **byte-exact** - the previous behaviour (compare dithered bytes).
- **keyed** - the fixed behaviour (compare dither-independent keys).

Transaction time uses the per-zone cost fitted from the earlier acknowledged
short-payload probe on this 48-zone NL82K2: `3.0 + 0.383 * (zones - 1)` ms.

An earlier revision of this model compared the previous *dithered* frame against
the new *key*, which is not what `Updates::length` does, and produced a
misleading result. The corrected model compares like with like for each basis.

## Results (`results.json`)

| Generated static target | byte-exact prefix | keyed prefix | byte-exact | keyed |
| --- | ---: | ---: | ---: | ---: |
| uniform integer grey 128 | 1.0 | 1.0 | 3.0 ms | 3.0 ms |
| uniform fractional grey 128.4 | 45.3 | 1.0 | 20.0 ms | 3.0 ms |
| uniform dim fractional 24.7 | 46.0 | 1.0 | 20.2 ms | 3.0 ms |
| fractional gradient | 45.2 | 1.0 | 19.9 ms | 3.0 ms |
| random calibrated colour | 46.3 | 1.0 | 20.4 ms | 3.0 ms |
| mostly black, two lit zones | 12.6 | 1.0 | 7.5 ms | 3.0 ms |

A target whose calibrated values are already integers is unaffected: its dithered
bytes never move, which is precisely why the defect was easy to miss.

## Limits

- These are **generated static targets**, not screen content. They establish the
  mechanism and bound the static case; they do not predict a gain for live
  desktop or gaming content, where the target genuinely changes between frames.
- The transaction-time column is a fitted model over earlier measurements, not a
  new measurement. The short-payload probe's own ACK times are host timings and
  are not emitted-light latency.
- No live comparison of the two policies has been run on hardware. A bounded,
  exclusive-ownership A/B with the same binary remains the next evidence.

Reproduce with:

```bash
python3 dither_prefix_model.py > results.json
```

Ruff passes on the script; it reads no files, opens no sockets and has no device
adapter.
