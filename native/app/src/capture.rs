//! KWin ScreenShot2 capture without Qt, root access or a privileged helper.
use anyhow::{bail, ensure, Context, Result};
use rustix::event::{poll, PollFd, PollFlags, Timespec};
use std::collections::HashMap;
use std::os::fd::OwnedFd;
use std::time::{Duration, Instant};
use zbus::blocking::Proxy;
use zbus::zvariant::{Fd, OwnedValue, Value};

pub struct Frame {
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<u8>,
}
#[derive(Debug, Clone, serde::Serialize)]
pub struct CaptureTimes {
    pub reply_ms: f64,
    pub pipe_ms: f64,
    pub decode_ms: f64,
    pub format: usize,
}
pub struct KwinCapture {
    proxy: Proxy<'static>,
    monitor: String,
    raw: Vec<u8>,
    rgb: Vec<u8>,
}
impl KwinCapture {
    pub fn new(monitor: String) -> Result<Self> {
        let connection = zbus::blocking::connection::Builder::session()?
            .method_timeout(Duration::from_secs(2))
            .build()?;
        let proxy = Proxy::new_owned(
            connection,
            "org.kde.KWin.ScreenShot2",
            "/org/kde/KWin/ScreenShot2",
            "org.kde.KWin.ScreenShot2",
        )?;
        Ok(Self {
            proxy,
            monitor,
            raw: Vec::new(),
            rgb: Vec::new(),
        })
    }
    pub fn capture(&mut self) -> Result<Frame> {
        Ok(self.capture_timed()?.0)
    }
    /// Keep the raw and decoded buffers between captures. A full-size frame is
    /// tens of MiB, so a fresh allocation per frame costs page faults and an
    /// mmap/munmap pair for no benefit: every byte is overwritten anyway.
    pub fn recycle(&mut self, pixels: Vec<u8>) {
        keep_larger(&mut self.rgb, pixels);
    }
    pub fn capture_timed(&mut self) -> Result<(Frame, CaptureTimes)> {
        let started = Instant::now();
        let (read, write) = rustix::pipe::pipe()?;
        let fd = Fd::from(&write);
        let options: HashMap<&str, Value<'_>> =
            HashMap::from([("native-resolution", Value::from(true))]);
        let reply: HashMap<String, OwnedValue> = if self.monitor.is_empty() {
            self.proxy.call("CaptureActiveScreen", &(options, fd))?
        } else {
            self.proxy
                .call("CaptureScreen", &(&self.monitor, options, fd))?
        };
        let reply_ms = started.elapsed().as_secs_f64() * 1000.0;
        drop(write);
        let kind = <&str>::try_from(reply.get("type").context("Missing capture type")?)?;
        ensure!(kind == "raw", "Unsupported capture payload type");
        let integer = |key: &str| -> Result<usize> {
            let value = reply
                .get(key)
                .with_context(|| format!("Missing capture {key}"))?;
            let n = u32::try_from(value).with_context(|| format!("Invalid capture {key}"))?;
            Ok(n as usize)
        };
        let (width, height, stride, format) = (
            integer("width")?,
            integer("height")?,
            integer("stride")?,
            integer("format")?,
        );
        ensure!(
            width > 0 && height > 0 && width <= 16384 && height <= 16384,
            "Invalid capture dimensions"
        );
        let size = stride
            .checked_mul(height)
            .context("Capture size overflow")?;
        ensure!(size <= 128 * 1024 * 1024, "Capture exceeds 128 MiB");
        let pipe_start = Instant::now();
        read_frame_into(&read, &mut self.raw, size, Duration::from_secs(2))?;
        let pipe_ms = pipe_start.elapsed().as_secs_f64() * 1000.0;
        let decode_start = Instant::now();
        let mut pixels = std::mem::take(&mut self.rgb);
        if let Err(error) = decode_into(
            &mut pixels,
            &self.raw[..size],
            width,
            height,
            stride,
            format,
        ) {
            self.recycle(pixels);
            return Err(error);
        }
        let frame = Frame {
            width,
            height,
            pixels,
        };
        let decode_ms = decode_start.elapsed().as_secs_f64() * 1000.0;
        Ok((
            frame,
            CaptureTimes {
                reply_ms,
                pipe_ms,
                decode_ms,
                format,
            },
        ))
    }
}

/// Keep the larger of two frame buffers so a resize cannot shrink the pool.
fn keep_larger(current: &mut Vec<u8>, candidate: Vec<u8>) {
    if candidate.capacity() > current.capacity() {
        *current = candidate;
    }
}

#[cfg(test)]
fn read_frame(fd: &OwnedFd, size: usize, timeout: Duration) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    read_frame_into(fd, &mut data, size, timeout)?;
    Ok(data)
}

/// Fill `data[..size]` from the capture pipe, reusing its allocation.
fn read_frame_into(fd: &OwnedFd, data: &mut Vec<u8>, size: usize, timeout: Duration) -> Result<()> {
    if data.len() < size {
        data.resize(size, 0);
    }
    let mut offset = 0;
    let started = Instant::now();
    while offset < size {
        let remaining = timeout
            .checked_sub(started.elapsed())
            .context("Capture timed out")?;
        let timeout = Timespec {
            tv_sec: remaining.as_secs() as i64,
            tv_nsec: remaining.subsec_nanos() as i64,
        };
        let mut polls = [PollFd::new(fd, PollFlags::IN)];
        ensure!(poll(&mut polls, Some(&timeout))? > 0, "Capture timed out");
        let n = rustix::io::read(fd, &mut data[offset..size])?;
        ensure!(n > 0, "Truncated capture pipe");
        offset += n;
    }
    Ok(())
}

pub fn decode(
    data: &[u8],
    width: usize,
    height: usize,
    stride: usize,
    format: usize,
) -> Result<Frame> {
    let mut pixels = Vec::new();
    decode_into(&mut pixels, data, width, height, stride, format)?;
    Ok(Frame {
        width,
        height,
        pixels,
    })
}

/// Decode into a buffer that can be handed back for the next capture.
fn decode_into(
    pixels: &mut Vec<u8>,
    data: &[u8],
    width: usize,
    height: usize,
    stride: usize,
    format: usize,
) -> Result<()> {
    let bytes_per_pixel = match format {
        4..=6 | 16..=18 => 4,
        13 | 29 => 3,
        _ => bail!("Unsupported capture colour format {format}; refusing an inaccurate conversion"),
    };
    ensure!(width > 0 && height > 0, "Empty capture");
    ensure!(
        stride >= width.checked_mul(bytes_per_pixel).context("Row overflow")?,
        "Invalid capture stride"
    );
    ensure!(
        data.len() >= stride.checked_mul(height).context("Capture overflow")?,
        "Truncated raw frame"
    );
    let output_size = width
        .checked_mul(height)
        .and_then(|n| n.checked_mul(3))
        .context("RGB size overflow")?;
    // Convert packed capture pixels once. Alpha is checked per small block,
    // retaining exact unpremultiplication without scanning the whole frame first.
    let argb = matches!(format, 4..=6);
    let rgba = matches!(format, 16..=18);
    let premultiplied = matches!(format, 6 | 18);
    pixels.resize(output_size, 0);
    if argb || rgba {
        for row in 0..height {
            let source = &data[row * stride..row * stride + width * 4];
            let destination = &mut pixels[row * width * 3..(row + 1) * width * 3];
            if rgba {
                packed_rgb_row::<0, 1, 2, 3>(source, destination, premultiplied);
            } else if cfg!(target_endian = "little") {
                packed_rgb_row::<2, 1, 0, 3>(source, destination, premultiplied);
            } else {
                packed_rgb_row::<1, 2, 3, 0>(source, destination, premultiplied);
            }
        }
        return Ok(());
    }
    for row in 0..height {
        let source = &data[row * stride..row * stride + width * bytes_per_pixel];
        let destination = &mut pixels[row * width * 3..(row + 1) * width * 3];
        for (pixel, output) in source
            .chunks_exact(bytes_per_pixel)
            .zip(destination.chunks_exact_mut(3))
        {
            let rgb = if format == 29 {
                [pixel[2], pixel[1], pixel[0]]
            } else {
                [pixel[0], pixel[1], pixel[2]]
            };
            output.copy_from_slice(&rgb);
        }
    }
    Ok(())
}

// Four pixels at a time make the opaque path a packed channel shuffle. Every
// non-opaque block and remainder uses the same integer rounding/clamping as the
// scalar QImage reference. No SIMD intrinsics or unchecked accesses are needed.
fn packed_rgb_row<const R: usize, const G: usize, const B: usize, const A: usize>(
    source: &[u8],
    destination: &mut [u8],
    premultiplied: bool,
) {
    let full_source = source.len() / 16 * 16;
    let full_destination = full_source / 4 * 3;
    for (s, d) in source[..full_source]
        .chunks_exact(16)
        .zip(destination[..full_destination].chunks_exact_mut(12))
    {
        if !premultiplied || s[A] & s[A + 4] & s[A + 8] & s[A + 12] == 255 {
            d.copy_from_slice(&[
                s[R],
                s[G],
                s[B],
                s[R + 4],
                s[G + 4],
                s[B + 4],
                s[R + 8],
                s[G + 8],
                s[B + 8],
                s[R + 12],
                s[G + 12],
                s[B + 12],
            ]);
        } else {
            for (s, d) in s.chunks_exact(4).zip(d.chunks_exact_mut(3)) {
                convert_pixel::<R, G, B, A>(s, d, true);
            }
        }
    }
    for (s, d) in source[full_source..]
        .chunks_exact(4)
        .zip(destination[full_destination..].chunks_exact_mut(3))
    {
        convert_pixel::<R, G, B, A>(s, d, premultiplied);
    }
}
fn convert_pixel<const R: usize, const G: usize, const B: usize, const A: usize>(
    source: &[u8],
    destination: &mut [u8],
    premultiplied: bool,
) {
    let mut rgb = [source[R], source[G], source[B]];
    let alpha = source[A];
    if premultiplied && alpha < 255 {
        rgb = rgb.map(|code| {
            if alpha == 0 {
                0
            } else {
                ((u32::from(code) * 255 + u32::from(alpha) / 2) / u32::from(alpha)).min(255) as u8
            }
        });
    }
    destination.copy_from_slice(&rgb);
}

#[cfg(test)]
mod pipe_tests {
    use super::*;
    use std::io::Write;

    fn transfer(data: Vec<u8>, capacity: Option<usize>) -> (Vec<u8>, Duration, usize) {
        let (read, write) = rustix::pipe::pipe().unwrap();
        if let Some(capacity) = capacity {
            // Match the proposed best-effort policy: permission/quota failure
            // keeps the kernel's usable default, never requires privileges.
            let _ = rustix::pipe::fcntl_setpipe_size(&read, capacity);
        }
        let actual_capacity = rustix::pipe::fcntl_getpipe_size(&read).unwrap();
        let size = data.len();
        let writer = std::thread::spawn(move || {
            std::fs::File::from(write).write_all(&data).unwrap();
        });
        let start = Instant::now();
        let received = read_frame(&read, size, Duration::from_secs(2)).unwrap();
        let elapsed = start.elapsed();
        writer.join().unwrap();
        (received, elapsed, actual_capacity)
    }

    #[test]
    fn pipe_reader_reuses_one_allocation_across_frames() {
        let data: Vec<u8> = (0..4096).map(|i| (i * 13 + 5) as u8).collect();
        let mut buffer = Vec::new();
        let mut allocation = std::ptr::null();
        for frame in 0..3 {
            let (read, write) = rustix::pipe::pipe().unwrap();
            let bytes = data.clone();
            let writer = std::thread::spawn(move || {
                std::fs::File::from(write).write_all(&bytes).unwrap();
            });
            read_frame_into(&read, &mut buffer, data.len(), Duration::from_secs(2)).unwrap();
            writer.join().unwrap();
            assert_eq!(&buffer[..data.len()], &data[..], "frame {frame}");
            if frame == 0 {
                allocation = buffer.as_ptr();
            }
            assert_eq!(buffer.as_ptr(), allocation, "frame {frame} reuses the pool");
        }
    }

    #[test]
    fn the_buffer_pool_never_shrinks_and_keeps_the_larger_allocation() {
        let mut pool = Vec::with_capacity(8);
        keep_larger(&mut pool, Vec::with_capacity(64));
        assert!(pool.capacity() >= 64);
        let retained = pool.as_ptr();
        keep_larger(&mut pool, Vec::with_capacity(4));
        assert_eq!(pool.as_ptr(), retained);
        assert!(pool.capacity() >= 64);
    }

    #[test]
    fn reused_decode_buffer_keeps_every_pixel_and_the_same_allocation() {
        let (width, height, stride) = (7, 3, 36);
        let data: Vec<u8> = (0..stride * height).map(|i| (i * 31 + 7) as u8).collect();
        for format in [4, 16, 17, 29] {
            let reference = decode(&data, width, height, stride, format).unwrap();
            let mut pixels = Vec::new();
            decode_into(&mut pixels, &data, width, height, stride, format).unwrap();
            assert_eq!(pixels, reference.pixels, "format {format}");
            let allocation = pixels.as_ptr();
            // A second capture reuses the same buffer and writes the same bytes.
            decode_into(&mut pixels, &data, width, height, stride, format).unwrap();
            assert_eq!(pixels, reference.pixels, "format {format}");
            assert_eq!(pixels.as_ptr(), allocation, "format {format}");
        }
        // A smaller frame after a larger one keeps the decoded prefix exact.
        let mut pixels = vec![9; 4096];
        decode_into(&mut pixels, &data, 2, 1, 8, 16).unwrap();
        assert_eq!(pixels, decode(&data, 2, 1, 8, 16).unwrap().pixels);
    }

    #[test]
    fn capture_pipe_preserves_every_byte_across_short_reads_and_capacities() {
        let data: Vec<_> = (0..3 * 1024 * 1024).map(|i| (i * 37) as u8).collect();
        for capacity in [None, Some(1024 * 1024)] {
            let (received, _, _) = transfer(data.clone(), capacity);
            assert_eq!(received, data);
        }
    }

    #[test]
    fn closed_capture_pipe_reports_truncation() {
        let (read, write) = rustix::pipe::pipe().unwrap();
        rustix::io::write(&write, &[1, 2, 3]).unwrap();
        drop(write);
        let error = read_frame(&read, 4, Duration::from_secs(1)).unwrap_err();
        assert!(error.to_string().contains("Truncated"));
    }

    #[test]
    fn open_but_stalled_capture_pipe_remains_bounded() {
        let (read, _write) = rustix::pipe::pipe().unwrap();
        let error = read_frame(&read, 4, Duration::from_millis(20)).unwrap_err();
        assert!(error.to_string().contains("timed out"));
    }

    #[test]
    #[ignore = "operator-run synthetic 4K pipe benchmark, not a CI timing gate"]
    fn paired_4k_pipe_transfer_benchmark() {
        let data: Vec<_> = (0..3840 * 2160 * 4).map(|i| (i * 37) as u8).collect();
        for _ in 0..2 {
            for capacity in [None, Some(1024 * 1024)] {
                assert_eq!(transfer(data.clone(), capacity).0, data);
            }
        }
        let mut trials = Vec::new();
        for pair in 0..12 {
            for enlarged in if pair % 2 == 0 {
                [false, true]
            } else {
                [true, false]
            } {
                let (received, elapsed, capacity) =
                    transfer(data.clone(), enlarged.then_some(1024 * 1024));
                assert_eq!(received, data);
                trials.push(serde_json::json!({"pair":pair,"enlarged":enlarged,
                    "actual_capacity":capacity,"transfer_ms":elapsed.as_secs_f64()*1000.0}));
            }
        }
        println!(
            "{}",
            serde_json::json!({"scope":"Generated 4K raw bytes, paired AB/BA kernel pipe transfers with production reader; no compositor, colour conversion, USB or optical timing. Allocation included in reader timing; exact byte equality in every trial.","trials":trials})
        );
    }
}
