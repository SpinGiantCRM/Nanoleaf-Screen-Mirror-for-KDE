# The remaining response floor

16 October 2026. What the ~21 ms full-frame USB transaction is made of, what has
already been ruled out, and what is left. This records analysis of existing
evidence only: no USB command, capture, firmware operation or configuration
change produced it. Numbers and reproduction are in
[perf/ack-budget-2026-10-16](../perf/ack-budget-2026-10-16/README.md).

## Where the ~21 ms goes

One 48-zone full-strip frame, measured on this unit:

| Component | Median | Share |
| --- | ---: | ---: |
| Host writes (3 HID reports at full-speed 1 ms polling) | 3.968 ms | 18.9% |
| Controller ACK | 17.030 ms | 81.1% |
| **Total** | **20.998 ms** | 100% |

The controller ACK is a fixed floor plus per-zone work:

- **3.024 ms** is paid even by a 48-zone *all-black* frame, so it is per-transaction
  overhead rather than LED output.
- **About 0.307 ms per active (non-zero) zone** above the first, i.e. **14.443 ms**
  for 47 active zones. One lit zone is free (3.023 ms against 3.024 ms for none),
  so the charge starts at the second.

At 47 active zones that is **298 us per zone**. For the raw code-8 case it is
**257.8 us per zone**, within 1% of **3 bytes at 115200 baud 8N1 (260.4 us)**.
WS2812-class one-wire signalling needs about **30 us per zone**, so this
controller is roughly **10x slower per zone** than ordinary addressable-LED
signalling.

The value dependence (257.8 us at code 8 against 298.0 us at code 64) and the
step at value 16 mean this is **not** a fixed-length serial frame, so the 115200
match is a transfer-rate coincidence, not a chip identification. The honest
statement is: the controller spends about 260-300 us per active zone, and
whether that is a hardware link rate or firmware work cannot be decided from
host timings.

## Why the host cannot reduce it further

Every host-side submission property has already been tested on this controller
and none reduced the wait:

| Tested host-side change | Result |
| --- | --- |
| One 148-byte write instead of three reports | Same ~21 ms; writes ~3.93 ms either way |
| HIDAPI `send_output_report` (`HIDIOCSOUTPUT`) | Same ~21 ms |
| Report gaps of 250/500/1000/2000 us | No gain; longer gaps were slower |
| Global controller brightness 1/16/32/64/100/255 | Code-8 totals 18.995-18.999 ms, no bypass |
| Padded final report, 63-byte and 60-byte chunks | No gain; varied colours ~1 ms slower |
| `GET_REPORT` to retrieve the ACK early | Rejected; blocks ~5.45 s |
| Two frames overlapped before the first ACK | Unreliable; sustained trains lost replies |
| Shortened prefix (only changed leading zones) | **Real gain; shipped and now corrected** |

Full detail: [USB_ACK_PATH_EXPERIMENTS.md](USB_ACK_PATH_EXPERIMENTS.md),
[USB_OVERLAP_EXPERIMENT.md](USB_OVERLAP_EXPERIMENT.md),
[USB_POSITION_AND_REPEAT_RESEARCH.md](USB_POSITION_AND_REPEAT_RESEARCH.md).

The 3.968 ms of host writes is also at its floor: the 147-byte TLV needs three
64-byte endpoint packets, and a full-speed interrupt endpoint is polled once per
1 ms frame. Fewer reports is not possible for a full frame.

## The only host-side lever, and its limit

The device charges per **active** zone, and an omitted trailing zone retains its
acknowledged bytes at no cost. So the one knob the host owns is **how many zones
it transmits**, which is exactly what the shortened-prefix feature controls.

That lever was largely broken until this change: prefix selection compared
dithered bytes, so an eight-phase dither advance looked like a change in nearly
every zone and an unchanged image still sent a near-full frame (see
[SHORT_UPDATES.md](SHORT_UPDATES.md) and
[perf/dither-prefix-2026-10-16](../perf/dither-prefix-2026-10-16/README.md)).
With a dither-independent key the prefix now tracks real change.

This is the limit of the lever. For a change that genuinely spans the whole
strip, every zone is active, the prefix is 48, and the ~17 ms is unavoidable.
No host-side change can shorten it.

## What is left

**1. Controller firmware.** The prize is real and now quantified: at WS2812-class
signalling, 48 zones would take about **1.4 ms** instead of ~15 ms, which would
remove about **60%** of the current transaction (the 3 ms ACK floor and the ~4 ms
of USB reporting would remain). Closing that gap needs the
controller to drive its LEDs faster, which means knowing whether the ~260-300 us
per zone is a fixed link rate or firmware work - the question host timings
cannot answer.

**2. A replacement controller.** An RP2040 or ESP32 driving the same strip at
conventional rates would reach the same ~1.4 ms class of result. This needs the
strip's LED protocol and pinout, which are still unidentified; no public teardown
of this exact strip exists, and Nanoleaf has used a proprietary inter-tile bus on
other products, so the strip cannot be assumed to be a standard WS2812 chain.

Both paths remain gated exactly as recorded before:

- firmware is gated on an independent reversion path
  ([WCH_BACKUP_RECOVERY.md](WCH_BACKUP_RECOVERY.md)); nothing is safe to flash
- a replacement controller is gated on identifying the LED link, which needs a
  non-destructive bus capture across the controller/strip connection

Neither is available with the enclosure closed on today's evidence.

## Verdict

The host-side latency work is finished. The residual ~21 ms for a whole-strip
change is the controller driving 47 active zones at 260-300 us each plus 3 ms of
per-transaction overhead and ~4 ms of full-speed USB reporting. The remaining
gain is a firmware or controller-replacement project, not a transport change,
and it stays behind the reversion gate until a recovery path exists.
