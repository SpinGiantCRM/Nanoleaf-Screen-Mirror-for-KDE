//! Full-pixel SDR sRGB byte sampling. HDR/FP16/PQ are deliberately not accepted.
//! Caller supplies effective rectangles after existing anchoring/privacy logic.

use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    InvalidDimensions,
    InvalidStride,
    TruncatedFrame,
    GeometryOverflow,
    OutputLength,
    InvalidHistogram,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for Error {}

#[derive(Debug, Clone, Copy)]
pub struct ZoneRect {
    pub x: i64,
    pub y: i64,
    pub width: i64,
    pub height: i64,
}

/// Borrowed RGB8 pixels, with checked dimensions and explicit byte stride.
pub struct SdrRgb8Frame<'a> {
    pub(crate) data: &'a [u8],
    pub(crate) width: usize,
    pub(crate) height: usize,
    pub(crate) stride: usize,
}

impl<'a> SdrRgb8Frame<'a> {
    pub fn new(data: &'a [u8], width: usize, height: usize, stride: usize) -> Result<Self, Error> {
        if width == 0 || height == 0 {
            return Err(Error::InvalidDimensions);
        }
        i64::try_from(width).map_err(|_| Error::GeometryOverflow)?;
        i64::try_from(height).map_err(|_| Error::GeometryOverflow)?;
        let row_bytes = width.checked_mul(3).ok_or(Error::GeometryOverflow)?;
        if stride < row_bytes {
            return Err(Error::InvalidStride);
        }
        let required = (height - 1)
            .checked_mul(stride)
            .and_then(|offset| offset.checked_add(row_bytes))
            .ok_or(Error::GeometryOverflow)?;
        if data.len() < required {
            return Err(Error::TruncatedFrame);
        }
        Ok(Self {
            data,
            width,
            height,
            stride,
        })
    }
}

#[derive(Debug, Default, Clone, Copy)]
pub struct ZoneSample {
    pub srgb: [u8; 3],
    pub linear_rgb: [f32; 3],
    pub encoded_variance: f64,
    pub pixel_count: u64,
}

pub struct SdrSampler {
    pub(crate) linear_codes: [f32; 256],
    // Reduced-form tables. Each holds the same value the loop used to compute
    // per bin, as float64, so the summation stays bit-identical.
    linear_codes_f64: [f64; 256],
    codes_f64: [f64; 256],
    squares_f64: [f64; 256],
}

impl Default for SdrSampler {
    fn default() -> Self {
        let linear_codes: [f32; 256] = std::array::from_fn(|code| {
            let encoded = code as f64 / 255.0;
            let linear = if encoded <= 0.04045 {
                encoded / 12.92
            } else {
                ((encoded + 0.055) / 1.055).powf(2.4)
            };
            linear as f32
        });
        Self {
            linear_codes,
            linear_codes_f64: std::array::from_fn(|code| f64::from(linear_codes[code])),
            codes_f64: std::array::from_fn(|code| code as f64),
            // Every operand below is an exact integer well inside 2^53, so
            // (count * code) * code and count * (code * code) are equal.
            squares_f64: std::array::from_fn(|code| (code * code) as f64),
        }
    }
}

impl SdrSampler {
    /// Linear-light reduction using caller-supplied, normalized spatial weights.
    /// Preserve float32 weight values with a float64 reduction, as the reference
    /// does. Do not renormalize a calibrated spatial kernel after rounding it.
    pub fn weighted_mean(&self, pixels: &[[u8; 3]], weights: &[f32]) -> Result<[u8; 3], Error> {
        if pixels.len() != weights.len() {
            return Err(Error::OutputLength);
        }
        if weights.iter().any(|w| !w.is_finite() || *w < 0.0) {
            return Err(Error::InvalidDimensions);
        }
        let mut sum = [0.0_f64; 3];
        for (pixel, &weight) in pixels.iter().zip(weights) {
            for c in 0..3 {
                sum[c] += f64::from(self.linear_codes[pixel[c] as usize]) * f64::from(weight);
            }
        }
        Ok(sum.map(|v| encode_srgb(v as f32)))
    }

    /// Existing highlight policies, with mixed/dark content guards. Full pixel
    /// coverage and float64 linear-light accumulation preserve neutral precision.
    /// `peak` selects the upper luminance quartile; otherwise prominence-weighted.
    /// The boolean reports the existing area-average guard, for diagnostics.
    pub fn highlight_mean(&self, pixels: &[[u8; 3]], peak: bool) -> Result<([u8; 3], bool), Error> {
        if pixels.is_empty() {
            return Ok(([0; 3], true));
        }
        if pixels.iter().all(|p| *p == pixels[0]) {
            let maximum = *pixels[0].iter().max().unwrap();
            return Ok((pixels[0], self.linear_codes[maximum as usize] < 0.0144));
        }
        let flat: Vec<u8> = pixels.iter().flatten().copied().collect();
        let view = SdrRgb8Frame::new(&flat, pixels.len(), 1, pixels.len() * 3)?;
        let rect = ZoneRect {
            x: 0,
            y: 0,
            width: pixels.len() as i64,
            height: 1,
        };
        let mixed = self.adaptive_native(&view, rect);
        if mixed.decision == crate::adaptive::MixedDecision::Mixed {
            return Ok((mixed.mixed_rgb, true));
        }
        let maximum = pixels.iter().flatten().copied().max().unwrap_or(0);
        if self.linear_codes[maximum as usize] < 0.0144 {
            return Ok((self.sample_zone(&view, rect).srgb, true));
        }
        let luminance: Vec<f32> = pixels
            .iter()
            .map(|p| 0.2126 * f32::from(p[0]) + 0.7152 * f32::from(p[1]) + 0.0722 * f32::from(p[2]))
            .collect();
        let weights: Vec<f32> = if peak {
            let mut sorted = luminance.clone();
            let index = (sorted.len() - 1) as f64 * 0.75;
            let lower = index.floor() as usize;
            let upper = index.ceil() as usize;
            let (before, upper_value, _) = sorted.select_nth_unstable_by(upper, f32::total_cmp);
            let high = *upper_value;
            let low = if lower == upper {
                high
            } else {
                before.iter().copied().fold(f32::NEG_INFINITY, f32::max)
            };
            let cutoff =
                (f64::from(low) * (1.0 - index.fract()) + f64::from(high) * index.fract()) as f32;
            luminance
                .iter()
                .map(|&v| if v >= cutoff { 1.0 } else { 0.0 })
                .collect()
        } else {
            let mean =
                luminance.iter().map(|&v| f64::from(v)).sum::<f64>() as f32 / pixels.len() as f32;
            let delta = 10.0 + 55.0 * (mean / 255.0).clamp(0.0, 1.0);
            pixels
                .iter()
                .zip(&luminance)
                .map(|(p, &lum)| {
                    let max = f32::from(*p.iter().max().unwrap());
                    let min = f32::from(*p.iter().min().unwrap());
                    let saturation = (max - min) / max.max(1.0);
                    let prominence = ((lum - mean) / delta).clamp(0.0, 1.0);
                    (0.30 + 0.35 * saturation + 0.20 * (lum / 255.0).powf(0.7).clamp(0.0, 1.0))
                        * prominence
                })
                .collect()
        };
        let weight_sum = weights.iter().map(|&w| f64::from(w)).sum::<f64>();
        if weight_sum <= 0.0 {
            return Ok((self.sample_zone(&view, rect).srgb, false));
        }
        let mut sum = [0.0_f64; 3];
        for (pixel, &weight) in pixels.iter().zip(&weights) {
            for c in 0..3 {
                sum[c] += f64::from(self.linear_codes[pixel[c] as usize]) * f64::from(weight);
            }
        }
        Ok((sum.map(|v| encode_srgb((v / weight_sum) as f32)), false))
    }

    pub fn sample_into(
        &self,
        frame: &SdrRgb8Frame<'_>,
        zones: &[ZoneRect],
        output: &mut [ZoneSample],
    ) -> Result<(), Error> {
        if output.len() != zones.len() {
            return Err(Error::OutputLength);
        }
        for (zone, sample) in zones.iter().zip(output.iter_mut()) {
            *sample = self.sample_zone(frame, *zone);
        }
        Ok(())
    }

    pub fn sample_zone(&self, frame: &SdrRgb8Frame<'_>, zone: ZoneRect) -> ZoneSample {
        if zone.width <= 0 || zone.height <= 0 {
            return ZoneSample::default();
        }
        // Match the recovered Python helper's clamp-origin, then clamp-size rule.
        let x = zone.x.clamp(0, frame.width as i64) as usize;
        let y = zone.y.clamp(0, frame.height as i64) as usize;
        let width = (zone.width as u64).min((frame.width - x) as u64) as usize;
        let height = (zone.height as u64).min((frame.height - y) as u64) as usize;
        if width == 0 || height == 0 {
            return ZoneSample::default();
        }
        let mut counts = [[0_u64; 256]; 3];
        for row in y..y + height {
            let offset = row * frame.stride + x * 3;
            for rgb in frame.data[offset..offset + width * 3].chunks_exact(3) {
                counts[0][usize::from(rgb[0])] += 1;
                counts[1][usize::from(rgb[1])] += 1;
                counts[2][usize::from(rgb[2])] += 1;
            }
        }
        // All geometry above is bounded by the validated frame byte length.
        let pixel_count = (width * height) as u64;
        self.reduce_histograms(&counts, pixel_count)
    }

    /// Validate externally produced integer histograms before colour reduction.
    /// A GPU can count pixels exactly and retain this CPU reference's float64
    /// linear-light reduction rather than changing floating summation order.
    pub fn sample_histograms(&self, counts: &[[u64; 256]; 3]) -> Result<ZoneSample, Error> {
        let totals = counts.map(|channel| channel.iter().try_fold(0_u64, |a, &b| a.checked_add(b)));
        let Some(n) = totals[0] else {
            return Err(Error::InvalidHistogram);
        };
        if totals.iter().any(|v| *v != Some(n)) {
            return Err(Error::InvalidHistogram);
        }
        Ok(self.reduce_histograms(counts, n))
    }

    /// One sequential pass per channel, which keeps the three dot products
    /// vectorisable. The precomputed tables hold exactly the values the loop
    /// used to derive per bin, so every sum is bit-identical to the reference.
    fn reduce_histograms(&self, counts: &[[u64; 256]; 3], pixel_count: u64) -> ZoneSample {
        if pixel_count == 0 {
            return ZoneSample::default();
        }
        let n = pixel_count as f64;
        let mut sample = ZoneSample {
            pixel_count,
            ..ZoneSample::default()
        };
        for (channel, histogram) in counts.iter().enumerate() {
            let mut linear_sum = 0.0;
            let mut encoded_sum = 0.0;
            let mut encoded_square_sum = 0.0;
            for code in 0..256 {
                let count = histogram[code] as f64;
                linear_sum += count * self.linear_codes_f64[code];
                encoded_sum += count * self.codes_f64[code];
                encoded_square_sum += count * self.squares_f64[code];
            }
            sample.linear_rgb[channel] = (linear_sum / n) as f32;
            sample.srgb[channel] = encode_srgb(sample.linear_rgb[channel]);
            sample.encoded_variance +=
                (encoded_square_sum / n - (encoded_sum / n).powi(2)).max(0.0) / 3.0;
        }
        sample
    }
}

fn encode_srgb(linear: f32) -> u8 {
    let linear = f64::from(linear).clamp(0.0, 1.0);
    let encoded = if linear <= 0.0031308 {
        12.92 * linear
    } else {
        1.055 * linear.powf(1.0 / 2.4) - 0.055
    };
    (encoded * 255.0).round_ties_even().clamp(0.0, 255.0) as u8
}

#[cfg(test)]
mod reduction_tests {
    use super::*;

    /// The previous implementation, kept verbatim as the exactness oracle.
    pub(super) fn reference(
        sampler: &SdrSampler,
        counts: &[[u64; 256]; 3],
        pixel_count: u64,
    ) -> ZoneSample {
        if pixel_count == 0 {
            return ZoneSample::default();
        }
        let n = pixel_count as f64;
        let mut sample = ZoneSample {
            pixel_count,
            ..ZoneSample::default()
        };
        for (channel, histogram) in counts.iter().enumerate() {
            let mut linear_sum = 0.0;
            let mut encoded_sum = 0.0;
            let mut encoded_square_sum = 0.0;
            for (code, count) in histogram.iter().enumerate() {
                let count = *count as f64;
                let encoded = code as f64;
                linear_sum += count * f64::from(sampler.linear_codes[code]);
                encoded_sum += count * encoded;
                encoded_square_sum += count * encoded * encoded;
            }
            sample.linear_rgb[channel] = (linear_sum / n) as f32;
            sample.srgb[channel] = encode_srgb(sample.linear_rgb[channel]);
            sample.encoded_variance +=
                (encoded_square_sum / n - (encoded_sum / n).powi(2)).max(0.0) / 3.0;
        }
        sample
    }

    #[test]
    fn single_pass_reduction_is_bit_identical_to_the_channel_major_reference() {
        let sampler = SdrSampler::default();
        let mut state = 0x2545_f491_4f6c_dd1d_u64;
        let mut next = |bound: u64| {
            state = state
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (state >> 33) % bound
        };
        // Dense, sparse, single-code, and every-zero histograms.
        let mut cases = Vec::new();
        let mut dense = [[0_u64; 256]; 3];
        for channel in &mut dense {
            channel.fill(200);
        }
        cases.push(dense);
        let mut sparse = [[0_u64; 256]; 3];
        for channel in &mut sparse {
            channel[40] = 5000;
            channel[41] = 3000;
        }
        cases.push(sparse);
        let mut single = [[0_u64; 256]; 3];
        for channel in &mut single {
            channel[255] = 7;
        }
        cases.push(single);
        cases.push([[0_u64; 256]; 3]);
        for _ in 0..64 {
            let mut channel = [0_u64; 256];
            for _ in 0..24 {
                channel[next(256) as usize] += next(4000);
            }
            // All three channels must hold the same total to be valid.
            let mut counts = [channel; 3];
            counts[2][0] = channel[1];
            counts[2][1] = channel[0];
            cases.push(counts);
        }
        for counts in cases {
            let total = counts[0].iter().sum::<u64>();
            let expected = reference(&sampler, &counts, total);
            let actual = sampler.sample_histograms(&counts).unwrap();
            assert_eq!(actual.srgb, expected.srgb);
            assert_eq!(actual.linear_rgb, expected.linear_rgb);
            assert_eq!(actual.encoded_variance, expected.encoded_variance);
            assert_eq!(actual.pixel_count, expected.pixel_count);
        }
    }
}

#[cfg(test)]
mod benchmarks {
    use super::reduction_tests::reference;
    use super::*;
    use std::time::Instant;

    /// Operator benchmark: the old channel-major loop and the table loop run
    /// side by side on the same black-boxed input, so neither can be hoisted.
    #[test]
    #[ignore = "operator benchmark, not a CI timing gate"]
    fn histogram_reduction_benchmark() {
        let sampler = SdrSampler::default();
        let mut dense = [[0_u64; 256]; 3];
        for channel in &mut dense {
            channel.fill(200);
        }
        let mut sparse = [[0_u64; 256]; 3];
        for channel in &mut sparse {
            channel[40] = 5000;
            channel[41] = 3000;
        }
        for (label, counts) in [("dense", dense), ("sparse", sparse)] {
            let total = counts[0].iter().sum::<u64>();
            let rounds = 4_000_u32;
            for (kind, old) in [("reference", true), ("tables", false)] {
                let start = Instant::now();
                let mut sum = 0_u64;
                for _ in 0..rounds {
                    for _zone in 0..48 {
                        let counts = std::hint::black_box(&counts);
                        let sample = if old {
                            reference(&sampler, counts, total)
                        } else {
                            sampler.reduce_histograms(counts, total)
                        };
                        sum += u64::from(sample.srgb[0]);
                    }
                }
                let ns = start.elapsed().as_nanos() as f64 / f64::from(rounds) / 48.0;
                println!(
                    "{label} {kind}: {ns:.1} ns/zone, {:.1} us/frame (48 zones), sum {sum}",
                    ns * 48.0 / 1000.0
                );
            }
        }
    }
}

#[cfg(test)]
mod constructor_benchmark {
    use super::*;
    use std::time::Instant;
    #[test]
    #[ignore = "operator benchmark, not a CI timing gate"]
    fn sampler_table_construction_cost() {
        let rounds = 20_000_u32;
        let start = Instant::now();
        let mut checksum = 0_u64;
        for _ in 0..rounds {
            checksum += std::hint::black_box(SdrSampler::default())
                .linear_codes
                .len() as u64;
        }
        let ns = start.elapsed().as_nanos() as f64 / f64::from(rounds);
        println!(
            "SdrSampler::default(): {ns:.1} ns each ({:.2} us), checksum {checksum}",
            ns / 1000.0
        );
    }
}
