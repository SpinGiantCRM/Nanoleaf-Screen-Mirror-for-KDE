# Cost audit of the running mirror

12 December 2026. Measured on this machine only: Hyprland 0.57, the explicitly
selected portal/Vulkan backend, manual 48 zones, target 240, automatic output.
No USB command, colour setting or calibration was changed to produce these
numbers. The only configuration change was the target-FPS field, used for one A/B
and restored afterwards. The LED output went dark for a few seconds at each
Stop/Start the comparisons needed; power and brightness were restored by the
app's normal path and the session was left mirroring.

## Method

- CPU: `utime+stime` from `/proc/<pid>/stat`, sampled over 15 s or 20 s windows,
  as percent of one core.
- GPU: `nvidia-smi --query-gpu=utilization.gpu,power.draw` once per second.
- Response: the app's own `--status` `response_summary`, which is a bounded
  512-sample window (`fresh` class).
- Profile: `perf record -p <pid> -F 499` for 8 s, `perf report --no-children`.
- Everything is read-only except the target-FPS A/B, which used Stop, `--reload`
  and Start with the original file restored afterwards.

## What the mirror costs

CPU, percent of one core, 15 s windows, same session:

| Process | Mirroring | Stopped |
| --- | ---: | ---: |
| capture helper | 4.33 | 0 (killed) |
| Hyprland | 8.07 | 4.80 |
| xdg-desktop-portal-hyprland | 0.87 | 0 |
| tray app | 0.80 | 0 |
| **Total** | **14.07** | **4.80** |

The mirroring delta is about **9.3% of one core**. GPU: 70-78 W while mirroring
against 66 W stopped, about **+7 W**, with 1 s sampling and an animated wallpaper
running in both cases. GPU utilisation read higher when stopped (27-38% against
39-40%), so utilisation is not a usable signal here; power is.

Steady state from `--status`: `usb_ms` p50 20.99, `effective_fps` 48.2, so the
output is **USB-limited at about 48 frames/s** and the 21 ms acknowledgment is the
floor. `capture_ms` p50 1.08-1.25, `processing_ms` p50 0.024.

## The target-FPS lever does not lower the cost

A/B in one session, 20 s windows, same content, target changed with Stop,
`--reload`, Start:

| | 240 | 60 |
| --- | ---: | ---: |
| tray app CPU | 0.85% | 0.70% |
| Hyprland CPU | 11.30% | 11.25% |
| xdph CPU | 1.00% | 0.95% |
| output rate | 48.1/s | 47.2/s |
| queue p50 / p95 | 4.06 / 7.88 ms | 8.79 / 18.26 ms |
| source-to-write p50 | 9.10 ms | 13.76 ms |
| source-to-ACK p50 | 25.82 ms | 30.41 ms |

Host load differed between windows (Hyprland reads 11.30% here against 8.07% in
the idle comparison), so the absolute CPU column is not comparable across tables.
The helper's own number at 60 was lost when the capture child restarted
mid-window, and is not claimed. Only the response percentiles and the output rate
are stable enough to compare between the two columns.

What the A/B does establish: the compositor and portal CPU did not fall when the
requested rate fell, because they produce on damage rather than on our request.
The only measured effect was **+4.7 ms of p50 response** for the frame actually
sent. The host priority order puts response before resources, so the target stays
at 240. This setting is a freshness control, not a cost control.

## Where the helper's CPU actually goes

`perf` on the live capture helper, 8 s, self time:

| Symbol | Share |
| --- | ---: |
| `nanoleaf_core::sampling::SdrSampler::reduce_histograms` | 18.2% |
| `nanoleaf_vulkan_probe::texture::TextureSampler::regions_rgb` | 14.1% |
| libc memcpy/memset region | 8.6% |
| `Application::plan` closure (letterbox decision) | 5.1% |
| NVIDIA driver (submission and waits) | ~15% total |
| `serde_json::Value` serialisation | 2.2% |
| `malloc` | 2.4% |
| `powf` (`encode_srgb`) | 1.3% |

`reduce_histograms` is the exact float64 linear-light reduction of the GPU
histograms; `regions_rgb` is the letterbox detector's edge readback. Both are part
of the verified colour and geometry contract, so any cut has to produce the same
bits.

A later 15 s profile at 3000 Hz put the self-time list at: `reduce_histograms`
10.9%, `regions_rgb` 7.7%, `TextureSampler::sample` 6.6%, `plan` closures 4.4%,
`malloc` 1.6%, `memchr` 1.4%, `write_all` 1.4%, `powf` + `pow` 2.1%. Shares are
of a slightly different total than the table above.

## Cost pass taken after this audit

Same output, same colour bytes; only the reduction loop and the readback
allocation changed.

| Change | Before | After | Saving |
| --- | ---: | ---: | ---: |
| `reduce_histograms`, dense 48-zone frame (ns/zone) | 1154 | 747 | 35.3% |
| `reduce_histograms`, sparse frame (ns/zone) | 1160 | 721 | 37.9% |
| `SdrSampler::default()` per frame | 3.21 µs | 0, built once | 3.21 µs |
| region readback buffer per frame | 36 KiB `create_buffer` | pooled | allocation removed |

The reduction now runs per channel over precomputed float64 tables
(`linear_codes_f64`, `codes_f64`, `squares_f64`) instead of indexing the three
tables inside one bin loop. A bin-outer loop over `u16` channels was tried first
and rejected: it de-vectorised to 947 ns per zone against the 202 ns per zone
scalar reference.

Live A/B on this machine, same tree, only `sampling.rs` and `texture.rs` reverted
for the before build, three 20 s windows each, portal/Vulkan backend, manual 48
zones, target 240:

| | helper CPU | helper CPU per prepared frame | tray app CPU |
| --- | ---: | ---: | ---: |
| before | 5.20 / 5.30 / 5.25% | 378 / 371 / 368 µs | 0.90 / 1.00 / 0.95% |
| after | 4.55 / 4.55 / 4.55% | 356 / 352 / 359 µs | 0.85 / 0.85 / 0.90% |

Helper CPU fell **13%**, 0.70 points of one core, and the CPU per prepared frame
fell **4.3%**. The per-frame column is the fair one: the two runs did not see the
same rate (127-143 prepared per second, written to USB at about 48 per second),
because the helper produces on compositor damage rather than on a timer.

Colour is unchanged by construction: `reduction_tests` compares the table version
against the original expression on deterministic pseudo-random histograms and
requires identical `u8` zone colours, and both benchmark inputs give identical
checksums. The GPU histograms, the sRGB encode, the tone map and the calibration
are untouched.

The tray app (0.85% of one core) profiles as 31% `__vdso_clock_gettime`, 31%
`encode_zone_frame` and 8% `Predictor::observe`. At this size the absolute saving
is under 0.3% of one core, so it was not worth a protocol change.

## Memory

Capture helper RSS 186 MB, high-water 217 MB, 13 threads. Four compositor buffers
at 3840x2160 BGRA are 4 x 31.6 MiB = 126 MiB of that; they are imported once per
buffer identity and cached, so re-importing per frame would trade 126 MB for
0.3-0.5 ms of driver work per frame. Keeping all four is the cheaper side.
Tray app RSS 15 MB, 16 threads.

## Change taken from this audit

`native/app/src/capture.rs`: the KWin ScreenShot2 path now keeps one raw pipe
buffer and one decoded buffer per capture object instead of allocating a
tens-of-MiB buffer per frame, and the decoded buffer is handed back by the worker
after processing. This removes an mmap/munmap pair and a full set of page faults
per captured frame. It cannot show in the numbers above because this session uses
the portal backend; the portal path has no such copy.

## Limits

- Single windows, no repeated ABBA, and a busy desktop (browser and wallpaper
  running). The spread is large: Hyprland read 8.07% in the idle window and
  11.30% in the A/B window, and mirroring totals ranged 14.1-17.3% of one core
  across the session. Treat the 9.3% headline as plus or minus about 3 points.
  Only the response columns and the output rate are stable enough to compare.
- The helper CPU at target 60 is not measured. That comparison is incomplete.
- GPU power is a 1 s driver counter, not an energy meter.
- No optical, colour, thermal or battery measurement. No USB or firmware change.
