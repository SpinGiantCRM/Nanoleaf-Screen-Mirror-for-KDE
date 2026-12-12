//! Narrow Linux Vulkan interop boundary. The app/colour crates remain safe Rust.
//! Capture buffers stay dequeued until GPU work and foreign ownership release
//! finish. Packed 8-bit, one image plane; explicit timelines remain opt-in.
pub mod border;
pub mod timeline;
use anyhow::{ensure, Context, Result};
use ash::vk;
use pipewire::{buffer::Buffer, spa};
use std::{collections::HashMap, os::unix::fs::MetadataExt};
use std::{
    os::fd::{AsRawFd, BorrowedFd, FromRawFd, OwnedFd},
    time::{Duration, Instant},
};

pub fn create_device(adapter: &wgpu::Adapter) -> Result<(wgpu::Device, wgpu::Queue)> {
    let features = wgpu::Features::VULKAN_EXTERNAL_MEMORY_DMA_BUF;
    ensure!(
        adapter.features().contains(features),
        "Vulkan DMA-BUF feature unavailable"
    );
    // SAFETY: The guard is borrowed, never destroyed or used after its adapter.
    let hal =
        unsafe { adapter.as_hal::<wgpu::hal::api::Vulkan>() }.context("Not a Vulkan adapter")?;
    let instance = hal.shared_instance().raw_instance();
    // SAFETY: Physical device belongs to the guarded instance.
    let supported =
        unsafe { instance.enumerate_device_extension_properties(hal.raw_physical_device()) }?;
    ensure!(
        supported.iter().any(|e| e
            .extension_name_as_c_str()
            .is_ok_and(|n| n == ash::ext::queue_family_foreign::NAME)),
        "Foreign queue ownership unsupported"
    );
    let mut extensions = hal.required_device_extensions(features);
    if !extensions.contains(&ash::ext::queue_family_foreign::NAME) {
        extensions.push(ash::ext::queue_family_foreign::NAME);
    }
    // SAFETY: Same physical device/instance; no resource mutation.
    let families =
        unsafe { instance.get_physical_device_queue_family_properties(hal.raw_physical_device()) };
    let family = families
        .iter()
        .position(|f| {
            f.queue_count > 0
                && f.queue_flags
                    .contains(vk::QueueFlags::GRAPHICS | vk::QueueFlags::COMPUTE)
        })
        .context("No graphics/compute queue")? as u32;
    let queues = [vk::DeviceQueueCreateInfo::default()
        .queue_family_index(family)
        .queue_priorities(&[1.0])];
    let pointers: Vec<_> = extensions.iter().map(|e| e.as_ptr()).collect();
    let mut physical_features = hal.physical_device_features(&extensions, features);
    let info = physical_features.add_to_device_create(
        vk::DeviceCreateInfo::default()
            .queue_create_infos(&queues)
            .enabled_extension_names(&pointers),
    );
    // SAFETY: Extensions were enumerated; feature chain comes from this adapter.
    let raw = unsafe { instance.create_device(hal.raw_physical_device(), &info, None) }?;
    let limits = wgpu::Limits::default();
    // SAFETY: Exact physical device, queue family, extensions, limits and features.
    // Ownership transfers to HAL on success. Cleanup below handles failure.
    let opened = match unsafe {
        hal.device_from_raw(
            raw.clone(),
            None,
            &extensions,
            features,
            &limits,
            &wgpu::MemoryHints::MemoryUsage,
            family,
            0,
        )
    } {
        Ok(device) => device,
        Err(error) => {
            // SAFETY: Creation failed before any work/resource reached this device.
            unsafe { raw.destroy_device(None) };
            return Err(error.into());
        }
    };
    drop(hal);
    let desc = wgpu::DeviceDescriptor {
        label: Some("Nanoleaf shared-frame Vulkan"),
        required_features: features,
        required_limits: limits,
        memory_hints: wgpu::MemoryHints::MemoryUsage,
        ..Default::default()
    };
    // SAFETY: OpenDevice was created using this exact adapter and feature set.
    Ok(unsafe { adapter.create_device_from_hal::<wgpu::hal::api::Vulkan>(opened, &desc) }?)
}

pub fn modifiers(device: &wgpu::Device, format: wgpu::TextureFormat) -> Result<Vec<u64>> {
    let format = vk_format(format)?;
    // SAFETY: Borrowed HAL guard, no destruction or concurrent queue use.
    let hal = unsafe { device.as_hal::<wgpu::hal::api::Vulkan>() }.context("Not Vulkan")?;
    let instance = hal.shared_instance().raw_instance();
    let physical = hal.raw_physical_device();
    let mut list = vk::DrmFormatModifierPropertiesListEXT::default();
    let mut props = vk::FormatProperties2::default().push_next(&mut list);
    // SAFETY: Extension feature is enabled; output chain remains alive.
    unsafe { instance.get_physical_device_format_properties2(physical, format, &mut props) };
    let mut entries = vec![
        vk::DrmFormatModifierPropertiesEXT::default();
        list.drm_format_modifier_count as usize
    ];
    list.p_drm_format_modifier_properties = entries.as_mut_ptr();
    let mut props = vk::FormatProperties2::default().push_next(&mut list);
    // SAFETY: Correct allocated count; vector/chain stable for duration of call.
    unsafe { instance.get_physical_device_format_properties2(physical, format, &mut props) };
    entries.truncate((list.drm_format_modifier_count as usize).min(entries.len()));
    let mut result = Vec::new();
    for entry in entries {
        if entry.drm_format_modifier_plane_count != 1
            || !entry
                .drm_format_modifier_tiling_features
                .contains(vk::FormatFeatureFlags::SAMPLED_IMAGE)
        {
            continue;
        }
        let mut external = vk::PhysicalDeviceExternalImageFormatInfo::default()
            .handle_type(vk::ExternalMemoryHandleTypeFlags::DMA_BUF_EXT);
        let mut modifier = vk::PhysicalDeviceImageDrmFormatModifierInfoEXT::default()
            .drm_format_modifier(entry.drm_format_modifier)
            .sharing_mode(vk::SharingMode::EXCLUSIVE);
        let info = vk::PhysicalDeviceImageFormatInfo2::default()
            .format(format)
            .ty(vk::ImageType::TYPE_2D)
            .tiling(vk::ImageTiling::DRM_FORMAT_MODIFIER_EXT)
            .usage(vk::ImageUsageFlags::SAMPLED | vk::ImageUsageFlags::TRANSFER_SRC)
            .push_next(&mut external)
            .push_next(&mut modifier);
        let mut ext = vk::ExternalImageFormatProperties::default();
        let mut properties = vk::ImageFormatProperties2::default().push_next(&mut ext);
        // SAFETY: Capability query uses valid owned extension chains only.
        if unsafe {
            instance.get_physical_device_image_format_properties2(physical, &info, &mut properties)
        }
        .is_ok()
            && ext
                .external_memory_properties
                .external_memory_features
                .contains(vk::ExternalMemoryFeatureFlags::IMPORTABLE)
        {
            result.push(entry.drm_format_modifier);
        }
    }
    result.sort_unstable();
    result.dedup();
    Ok(result)
}
fn vk_format(format: wgpu::TextureFormat) -> Result<vk::Format> {
    match format {
        wgpu::TextureFormat::Bgra8Unorm => Ok(vk::Format::B8G8R8A8_UNORM),
        wgpu::TextureFormat::Rgba8Unorm => Ok(vk::Format::R8G8B8A8_UNORM),
        _ => anyhow::bail!("Only packed non-sRGB 8-bit textures are supported"),
    }
}

#[repr(C)]
struct ExportSync {
    flags: u32,
    fd: i32,
}
fn wait_producer(fd: BorrowedFd<'_>) -> Result<()> {
    let mut sync = ExportSync { flags: 1, fd: -1 }; // DMA_BUF_SYNC_READ
                                                    // Linux UAPI _IOWR('b', 2, sizeof(dma_buf_export_sync_file)).
                                                    // SAFETY: live borrowed DMA-BUF FD; writable correctly sized UAPI struct.
    let result =
        unsafe { libc::ioctl(fd.as_raw_fd(), 0xc008_6202_u64 as libc::c_ulong, &mut sync) };
    ensure!(
        result == 0 && sync.fd >= 0,
        "DMA-BUF producer fence export failed: {}",
        std::io::Error::last_os_error()
    );
    // SAFETY: Successful ioctl returned a fresh, exclusively owned sync-file FD.
    let fence = unsafe { OwnedFd::from_raw_fd(sync.fd) };
    let mut poll = libc::pollfd {
        fd: fence.as_raw_fd(),
        events: libc::POLLIN,
        revents: 0,
    };
    let started = Instant::now();
    loop {
        // SAFETY: One valid pollfd, valid sync-file FD; timeout is bounded.
        let result = unsafe {
            libc::poll(
                &mut poll,
                1,
                2000_i32.saturating_sub(started.elapsed().as_millis().min(2000) as i32),
            )
        };
        if result < 0
            && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted
            && started.elapsed() < Duration::from_secs(2)
        {
            continue;
        }
        ensure!(
            result > 0
                && poll.revents & libc::POLLIN != 0
                && poll.revents & (libc::POLLERR | libc::POLLNVAL) == 0,
            "DMA-BUF producer fence not ready"
        );
        break;
    }
    Ok(())
}

/// Read exact encoded pixels while the imported texture is exclusively owned.
/// No texture/device handles are exposed or can escape to the caller.
pub struct RegionReader<'a> {
    sampler: &'a nanoleaf_vulkan_probe::TextureSampler,
    texture: &'a wgpu::Texture,
    bytes: usize,
    full: Option<Vec<u8>>,
    edges: Option<Vec<Vec<u8>>>,
    transfers: usize,
    rows: HashMap<u32, Vec<u8>>,
    columns: HashMap<u32, Vec<u8>>,
    last_row: Option<u32>,
    last_column: Option<u32>,
    row_forward: bool,
    column_forward: bool,
    row_batches: usize,
    column_batches: usize,
    column_range: Option<(u32, u32)>,
    row_totals: Option<Vec<[u32; 4]>>,
    column_totals: Option<(u32, u32, Vec<[u32; 4]>)>,
    summary_bytes: usize,
}
impl<'a> RegionReader<'a> {
    pub fn new(
        sampler: &'a nanoleaf_vulkan_probe::TextureSampler,
        texture: &'a wgpu::Texture,
    ) -> Self {
        Self {
            sampler,
            texture,
            bytes: 0,
            full: None,
            edges: None,
            transfers: 0,
            rows: HashMap::new(),
            columns: HashMap::new(),
            last_row: None,
            last_column: None,
            row_forward: true,
            column_forward: true,
            row_batches: 0,
            column_batches: 0,
            column_range: None,
            row_totals: None,
            column_totals: None,
            summary_bytes: 0,
        }
    }
    pub fn statistics(&self) -> (usize, usize) {
        (self.bytes, self.transfers)
    }
    /// Integer summary bytes, separate from exact RGB readback bytes.
    pub fn summary_bytes(&self) -> usize {
        self.summary_bytes
    }
    /// A certificate preserves the CPU threshold decision, NOT its exact mean.
    /// Outer edges, unsupported grids and uncertain cases use original pixels.
    pub fn row_luma_above(&mut self, y: u32, threshold: f32) -> Result<Option<bool>> {
        let h = self.texture.height();
        ensure!(y < h, "Invalid analysis row");
        if y == 0 || y == h - 1 || self.full.is_some() {
            return Ok(None);
        }
        let Some(index) = border::line_index(y, h) else {
            return Ok(None);
        };
        if self.row_totals.is_none() {
            let totals = self
                .sampler
                .line_sums(self.texture, false, 0, self.texture.width())?;
            self.summary_bytes += totals.len() * 16;
            self.transfers += 1;
            self.row_totals = Some(totals);
        }
        Ok(border::certify_luma_above(
            self.row_totals.as_ref().context("Missing row totals")?[index],
            threshold,
        ))
    }
    pub fn column_luma_above(
        &mut self,
        x: u32,
        top: u32,
        bottom: u32,
        threshold: f32,
    ) -> Result<Option<bool>> {
        let w = self.texture.width();
        ensure!(
            x < w && top < bottom && bottom <= self.texture.height(),
            "Invalid analysis column"
        );
        if x == 0 || x == w - 1 || self.full.is_some() {
            return Ok(None);
        }
        let Some(index) = border::line_index(x, w) else {
            return Ok(None);
        };
        if self
            .column_totals
            .as_ref()
            .is_none_or(|(a, b, _)| (*a, *b) != (top, bottom))
        {
            let totals = self.sampler.line_sums(self.texture, true, top, bottom)?;
            self.summary_bytes += totals.len() * 16;
            self.transfers += 1;
            self.column_totals = Some((top, bottom, totals));
        }
        Ok(border::certify_luma_above(
            self.column_totals
                .as_ref()
                .context("Missing column totals")?
                .2[index],
            threshold,
        ))
    }
    /// Uniform dark frames have exactly the full-image bounds in the CPU
    /// detector, including either side of its threshold. Edge equality only
    /// selects candidates: the GPU must prove EVERY normalized pixel equal.
    pub fn uniform_dark(&mut self) -> Result<bool> {
        self.edges()?;
        let Some(edges) = &self.edges else {
            return Ok(false);
        };
        let first = &edges[0][..3];
        if first.iter().any(|&v| v > 4)
            || edges
                .iter()
                .any(|line| line.chunks_exact(3).any(|rgb| rgb != first))
        {
            return Ok(false);
        }
        let uniform = self.sampler.is_uniform(self.texture)?;
        // This is flags, not RGB pixels. Count its IO separately from RGB bytes.
        self.transfers += 1;
        Ok(uniform)
    }
    fn edges(&mut self) -> Result<()> {
        if self.edges.is_some() || self.full.is_some() {
            return Ok(());
        }
        let (w, h) = (self.texture.width(), self.texture.height());
        let edges = self.sampler.regions_rgb(
            self.texture,
            &[
                [0, 0, w, 1],
                [0, h - 1, w, 1],
                [0, 0, 1, h],
                [w - 1, 0, 1, h],
            ],
        )?;
        ensure!(edges.len() == 4, "Incomplete edge readback batch");
        self.bytes += edges.iter().map(Vec::len).sum::<usize>();
        self.transfers += 1;
        self.edges = Some(edges);
        Ok(())
    }
    fn region(&mut self, rect: [u32; 4]) -> Result<Vec<u8>> {
        if let Some(rgb) = &self.full {
            let width = self.texture.width() as usize;
            ensure!(
                rect[0]
                    .checked_add(rect[2])
                    .is_some_and(|r| r <= self.texture.width())
                    && rect[1]
                        .checked_add(rect[3])
                        .is_some_and(|b| b <= self.texture.height()),
                "Invalid analysis rectangle"
            );
            let mut result = Vec::with_capacity(rect[2] as usize * rect[3] as usize * 3);
            for y in rect[1]..rect[1] + rect[3] {
                let i = (y as usize * width + rect[0] as usize) * 3;
                result.extend_from_slice(&rgb[i..i + rect[2] as usize * 3]);
            }
            return Ok(result);
        }
        let result = self.sampler.region_rgb(self.texture, rect)?;
        self.transfers += 1;
        self.bytes += result.len();
        Ok(result)
    }
    fn fallback_full(&mut self) -> Result<()> {
        if self.full.is_none() {
            let rgb = self.sampler.diagnostic_rgb(self.texture)?;
            self.bytes += rgb.len();
            self.transfers += 1;
            self.full = Some(rgb);
            self.rows.clear();
            self.columns.clear();
        }
        Ok(())
    }
    pub fn row(&mut self, y: u32) -> Result<Vec<u8>> {
        ensure!(y < self.texture.height(), "Invalid analysis row");
        let forward = self.last_row.is_none_or(|last| y >= last);
        if forward != self.row_forward {
            self.row_batches = 0;
            self.rows.clear();
        }
        self.row_forward = forward;
        self.last_row = Some(y);
        self.edges()?;
        if let Some(edges) = &self.edges {
            if y == 0 {
                return Ok(edges[0].clone());
            }
            if y == self.texture.height() - 1 {
                return Ok(edges[1].clone());
            }
        }
        if self.full.is_some() {
            return self.region([0, y, self.texture.width(), 1]);
        }
        if let Some(row) = self.rows.get(&y) {
            return Ok(row.clone());
        }
        // Exact detector scanlines, in its existing 8-pixel search order. One
        // bounded batch replaces individual copies; do not download all of 4K
        // merely because a dark title bar required a handful of row checks.
        if self.row_batches >= 2 {
            self.fallback_full()?;
            return self.region([0, y, self.texture.width(), 1]);
        }
        let positions = line_positions(y, forward, self.texture.height());
        let rects: Vec<_> = positions
            .iter()
            .map(|&row| [0, row, self.texture.width(), 1])
            .collect();
        let lines = self.sampler.regions_rgb(self.texture, &rects)?;
        ensure!(
            lines.len() == positions.len(),
            "Incomplete analysis row batch"
        );
        self.bytes += lines.iter().map(Vec::len).sum::<usize>();
        self.transfers += 1;
        self.row_batches += 1;
        self.rows = positions.into_iter().zip(lines).collect();
        self.rows.get(&y).cloned().context("Missing prefetched row")
    }
    pub fn column(&mut self, x: u32, top: u32, bottom: u32) -> Result<Vec<u8>> {
        ensure!(
            x < self.texture.width() && bottom > top && bottom <= self.texture.height(),
            "Invalid analysis column"
        );
        if self.column_range != Some((top, bottom)) {
            self.columns.clear();
            self.column_batches = 0;
            self.last_column = None;
            self.column_range = Some((top, bottom));
        }
        let forward = self.last_column.is_none_or(|last| x >= last);
        if forward != self.column_forward {
            self.column_batches = 0;
            self.columns.clear();
        }
        self.column_forward = forward;
        self.last_column = Some(x);
        self.edges()?;
        if let Some(edges) = &self.edges {
            let edge = if x == 0 {
                Some(&edges[2])
            } else if x == self.texture.width() - 1 {
                Some(&edges[3])
            } else {
                None
            };
            if let Some(edge) = edge {
                return Ok(edge
                    .get(top as usize * 3..bottom as usize * 3)
                    .context("Invalid analysis column")?
                    .to_vec());
            }
        }
        if self.full.is_some() {
            return self.region([x, top, 1, bottom - top]);
        }
        if let Some(column) = self.columns.get(&x) {
            return Ok(column.clone());
        }
        if self.column_batches >= 3 {
            self.fallback_full()?;
            return self.region([x, top, 1, bottom - top]);
        }
        let positions = line_positions(x, forward, self.texture.width());
        // Copy a contiguous band, not dozens of 1-pixel-wide rectangles:
        // GPU row alignment would otherwise pad every column to 256 bytes.
        let left = *positions.iter().min().context("Empty column batch")?;
        let right = *positions.iter().max().context("Empty column batch")?;
        let width = right - left + 1;
        let band = self
            .sampler
            .region_rgb(self.texture, [left, top, width, bottom - top])?;
        self.bytes += band.len();
        self.transfers += 1;
        self.column_batches += 1;
        self.columns.clear();
        for col in positions {
            let offset = (col - left) as usize * 3;
            let column = band
                .chunks_exact(width as usize * 3)
                .flat_map(|row| row[offset..offset + 3].iter().copied())
                .collect();
            self.columns.insert(col, column);
        }
        self.columns
            .get(&x)
            .cloned()
            .context("Missing prefetched column")
    }
}
// Fixed internal IO batching, not a sampling/FPS/quality setting. Every pixel
// requested by the existing detector still goes through its ordered CPU sum.
fn line_positions(start: u32, forward: bool, limit: u32) -> Vec<u32> {
    (0..32)
        .filter_map(|i| {
            if forward {
                start.checked_add(i * 8)
            } else {
                start.checked_sub(i * 8)
            }
        })
        .filter(|&v| v < limit)
        .collect()
}

#[cfg(test)]
mod analysis_lines_tests {
    use super::line_positions;
    #[test]
    fn ordered_prefetch_stays_bounded_at_both_edges_and_cannot_overflow() {
        assert_eq!(
            line_positions(8, true, 100),
            (8..100).step_by(8).collect::<Vec<_>>()
        );
        assert_eq!(
            line_positions(91, false, 100),
            (0..12).map(|i| 91 - i * 8).collect::<Vec<_>>()
        );
        assert_eq!(line_positions(0, false, 1), vec![0]);
        assert!(line_positions(0, true, 0).is_empty());
        assert!(line_positions(u32::MAX, true, u32::MAX).is_empty());
        assert_eq!(
            line_positions(u32::MAX - 1, true, u32::MAX),
            vec![u32::MAX - 1]
        );
        assert_eq!(line_positions(0, true, 16_384).len(), 32);
    }
}
/// A GPU sampler that exposes only colour statistics and optional diagnostic
/// bytes. Imported textures cannot escape the dequeued PipeWire buffer lifetime.
pub struct DmaSampler {
    sampler: nanoleaf_vulkan_probe::TextureSampler,
    cache: ImportCache,
}
#[derive(Default)]
struct ImportCache {
    frames: HashMap<FrameKey, CachedFrame>,
    timeline: Option<timeline::Device>,
    batch_waits: bool,
}
#[derive(Clone, Copy, Hash, PartialEq, Eq)]
struct FrameKey {
    inode: u64,
    dev: u64,
    width: u32,
    height: u32,
    packing: u32,
    modifier: u64,
    stride: u64,
    offset: u64,
}
struct CachedFrame {
    texture: wgpu::Texture,
    image: vk::Image,
    raw_device: ash::Device,
    family: u32,
}

pub struct SampledFrame {
    pub samples: Vec<nanoleaf_core::sampling::ZoneSample>,
    pub diagnostic_rgb: Option<Vec<u8>>,
    pub timings: serde_json::Value,
}
impl DmaSampler {
    pub fn new(
        device: wgpu::Device,
        queue: wgpu::Queue,
        width: u32,
        height: u32,
        zones: &[nanoleaf_core::sampling::ZoneRect],
    ) -> Result<Self> {
        Ok(Self {
            sampler: nanoleaf_vulkan_probe::TextureSampler::new(
                device, queue, width, height, zones,
            )?,
            cache: ImportCache {
                // Experimental only: live repeat timings were inconclusive.
                batch_waits: std::env::var_os("NANOLEAF_BATCH_GPU_WAITS").is_some(),
                ..Default::default()
            },
        })
    }
    pub fn plan_sample<T>(
        &mut self,
        buffer: &mut Buffer<'_>,
        format: spa::param::video::VideoInfoRaw,
        diagnostic: bool,
        plan: impl FnOnce(&mut RegionReader<'_>) -> Result<(Vec<nanoleaf_core::sampling::ZoneRect>, T)>,
    ) -> Result<(SampledFrame, T)> {
        self.plan_source(Source::PipeWire(buffer, format), diagnostic, plan)
    }
    /// [`Self::plan_sample`] for a frame from another capture source.
    pub fn plan_sample_frame<T>(
        &mut self,
        frame: DmaFrame<'_>,
        diagnostic: bool,
        plan: impl FnOnce(&mut RegionReader<'_>) -> Result<(Vec<nanoleaf_core::sampling::ZoneRect>, T)>,
    ) -> Result<(SampledFrame, T)> {
        self.plan_source(Source::Frame(frame), diagnostic, plan)
    }
    /// Drop cached imports, so buffers the producer has replaced (format
    /// change, stream switch) are not kept alive by this process.
    pub fn forget_imports(&mut self) {
        self.cache.frames.clear();
    }
    fn plan_source<T>(
        &mut self,
        source: Source<'_, '_>,
        diagnostic: bool,
        plan: impl FnOnce(&mut RegionReader<'_>) -> Result<(Vec<nanoleaf_core::sampling::ZoneRect>, T)>,
    ) -> Result<(SampledFrame, T)> {
        let device = self.sampler.device().clone();
        let queue = self.sampler.queue().clone();
        let sampler = &mut self.sampler;
        let started = Instant::now();
        let mut stages = serde_json::Value::Null;
        let (mut sampled, context) = with_texture(
            &mut self.cache,
            &mut stages,
            &device,
            &queue,
            source,
            |texture| {
                let analysis_started = Instant::now();
                let (zones, context, bytes, summary_bytes, transfers, full) = {
                    let mut reader = RegionReader::new(sampler, texture);
                    let (zones, context) = plan(&mut reader)?;
                    (
                        zones,
                        context,
                        reader.bytes,
                        reader.summary_bytes,
                        reader.transfers,
                        reader.full,
                    )
                };
                let analysis_ms = analysis_started.elapsed().as_secs_f64() * 1000.0;
                let zone_started = Instant::now();
                sampler.set_zones(&zones)?;
                let zone_update_ms = zone_started.elapsed().as_secs_f64() * 1000.0;
                let diagnostic_rgb = if diagnostic {
                    Some(match full {
                        Some(rgb) => rgb,
                        None => sampler.diagnostic_rgb(texture)?,
                    })
                } else {
                    None
                };
                let (samples, mut timings) = sampler.sample(texture)?;
                timings["analysis_rgb_bytes"] = serde_json::json!(bytes);
                timings["analysis_summary_bytes"] = serde_json::json!(summary_bytes);
                timings["analysis_ms"] = serde_json::json!(analysis_ms);
                timings["zone_update_ms"] = serde_json::json!(zone_update_ms);
                timings["analysis_transfer_batches"] = serde_json::json!(transfers);
                Ok((
                    SampledFrame {
                        samples,
                        diagnostic_rgb,
                        timings,
                    },
                    context,
                ))
            },
        )?;
        sampled.timings["interop"] = stages;
        sampled.timings["complete_frame_ms"] =
            serde_json::json!(started.elapsed().as_secs_f64() * 1000.0);
        Ok((sampled, context))
    }
    pub fn sample(
        &mut self,
        buffer: &mut Buffer<'_>,
        format: spa::param::video::VideoInfoRaw,
        diagnostic: bool,
    ) -> Result<SampledFrame> {
        self.sample_source(Source::PipeWire(buffer, format), diagnostic)
    }
    /// [`Self::sample`] for a frame from another capture source.
    pub fn sample_frame(&mut self, frame: DmaFrame<'_>, diagnostic: bool) -> Result<SampledFrame> {
        self.sample_source(Source::Frame(frame), diagnostic)
    }
    fn sample_source(&mut self, source: Source<'_, '_>, diagnostic: bool) -> Result<SampledFrame> {
        let sampler = &self.sampler;
        let started = Instant::now();
        let mut stages = serde_json::Value::Null;
        let mut result = with_texture(
            &mut self.cache,
            &mut stages,
            sampler.device(),
            sampler.queue(),
            source,
            |texture| {
                let diagnostic_rgb = if diagnostic {
                    Some(sampler.diagnostic_rgb(texture)?)
                } else {
                    None
                };
                // Sampling follows any diagnostic COPY_SRC operation, restoring the
                // SHADER_READ_ONLY state expected by the foreign release barrier.
                let (samples, timings) = sampler.sample(texture)?;
                Ok(SampledFrame {
                    samples,
                    diagnostic_rgb,
                    timings,
                })
            },
        )?;
        result.timings["interop"] = stages;
        result.timings["complete_frame_ms"] =
            serde_json::json!(started.elapsed().as_secs_f64() * 1000.0);
        result.timings["cached_images"] = serde_json::json!(self.cache.frames.len());
        Ok(result)
    }
}
/// One packed 8-bit DMA-BUF image plane, from a PipeWire buffer or a capture
/// library's frame. Borrowed only for one sampling call: the producer gets the
/// buffer back after that call returns, never earlier.
pub struct DmaFrame<'a> {
    pub fd: BorrowedFd<'a>,
    pub width: u32,
    pub height: u32,
    /// `Bgra8Unorm` or `Rgba8Unorm` (encoded bytes, never an sRGB view).
    pub format: wgpu::TextureFormat,
    pub modifier: u64,
    pub stride: u64,
    pub offset: u64,
    /// The producer's work on this buffer is known to be complete (its
    /// implicit fence or explicit acquire point was already waited for).
    /// Otherwise the implicit fence is waited for here.
    pub producer_ready: bool,
}
enum Source<'s, 'b> {
    PipeWire(&'s mut Buffer<'b>, spa::param::video::VideoInfoRaw),
    Frame(DmaFrame<'s>),
}
// Private: only the synchronous sampler above receives this borrowed texture.
fn with_texture<T>(
    cache: &mut ImportCache,
    stages: &mut serde_json::Value,
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    source: Source<'_, '_>,
    run: impl FnOnce(&wgpu::Texture) -> Result<T>,
) -> Result<T> {
    match source {
        Source::PipeWire(buffer, format) => {
            with_buffer(cache, stages, device, queue, buffer, format, run)
        }
        Source::Frame(frame) => {
            let mode = if frame.producer_ready {
                "producer-ready"
            } else {
                "implicit-sync-file"
            };
            let result = with_frame(
                &mut cache.frames,
                cache.batch_waits,
                stages,
                device,
                queue,
                frame,
                run,
            );
            if let Some(stage) = stages.as_object_mut() {
                stage.insert("sync_mode".into(), serde_json::json!(mode));
            }
            result
        }
    }
}
fn with_buffer<T>(
    cache: &mut ImportCache,
    stages: &mut serde_json::Value,
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    buffer: &mut Buffer<'_>,
    format: spa::param::video::VideoInfoRaw,
    run: impl FnOnce(&wgpu::Texture) -> Result<T>,
) -> Result<T> {
    let started = Instant::now();
    let width = format.size().width;
    let height = format.size().height;
    ensure!(
        format
            .flags()
            .contains(spa::param::video::VideoFlags::MODIFIER),
        "DMA-BUF modifier was not negotiated"
    );
    let texture_format = match format.format() {
        spa::param::video::VideoFormat::BGRA => wgpu::TextureFormat::Bgra8Unorm,
        spa::param::video::VideoFormat::RGBA => wgpu::TextureFormat::Rgba8Unorm,
        _ => anyhow::bail!("Unsupported DMA-BUF packing"),
    };
    ensure!(
        !format
            .flags()
            .contains(spa::param::video::VideoFlags::PREMULTIPLIED_ALPHA),
        "Premultiplied DMA-BUF requires verified alpha conversion"
    );
    let explicit = timeline::present(buffer);
    let lease = if explicit {
        if cache.timeline.is_none() {
            cache.timeline = Some(timeline::Device::open(device)?);
        }
        Some(timeline::Lease::acquire(
            buffer,
            cache.timeline.as_ref().context("Missing sync device")?,
        )?)
    } else {
        None
    };
    let planes = buffer.datas_mut();
    ensure!(
        planes.len() == if explicit { 3 } else { 1 }
            && planes[0].type_() == spa::buffer::DataType::DmaBuf,
        "Expected one DMA-BUF image plane with the negotiated synchronization layout"
    );
    let data = &planes[0];
    ensure!(
        data.fd() >= 0
            && !data.as_raw().chunk.is_null()
            && data.chunk().stride() > 0
            && !data
                .chunk()
                .flags()
                .contains(spa::buffer::ChunkFlags::CORRUPTED),
        "Invalid DMA-BUF layout/chunk"
    );
    // SAFETY: Data's FD is owned by the dequeued Buffer, alive until this call ends.
    let fd = unsafe { BorrowedFd::borrow_raw(data.fd()) };
    let frame = DmaFrame {
        fd,
        width,
        height,
        format: texture_format,
        modifier: format.modifier(),
        stride: data.chunk().stride() as u64,
        offset: u64::from(data.as_raw().mapoffset)
            .checked_add(u64::from(data.chunk().offset()))
            .context("DMA-BUF offset overflow")?,
        producer_ready: lease.is_some(),
    };
    let lease_ms = started.elapsed().as_secs_f64() * 1000.0;
    let result = with_frame(
        &mut cache.frames,
        cache.batch_waits,
        stages,
        device,
        queue,
        frame,
        run,
    );
    let release_started = Instant::now();
    if let Some(lease) = lease {
        lease.release()?;
    }
    let lease_release_ms = release_started.elapsed().as_secs_f64() * 1000.0;
    if let Some(stage) = stages.as_object_mut() {
        stage.insert(
            "sync_mode".into(),
            serde_json::json!(if explicit {
                "drm-syncobj-timeline"
            } else {
                "implicit-sync-file"
            }),
        );
        for (key, extra) in [
            ("producer_fence_ms", lease_ms),
            ("release_ms", lease_release_ms),
        ] {
            let total = stage.get(key).and_then(|v| v.as_f64()).unwrap_or_default() + extra;
            stage.insert(key.into(), serde_json::json!(total));
        }
    }
    result
}
fn with_frame<T>(
    frames: &mut HashMap<FrameKey, CachedFrame>,
    batch_waits: bool,
    stages: &mut serde_json::Value,
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    frame: DmaFrame<'_>,
    run: impl FnOnce(&wgpu::Texture) -> Result<T>,
) -> Result<T> {
    let started = Instant::now();
    let DmaFrame {
        fd: borrowed,
        width,
        height,
        format: texture_format,
        modifier,
        stride,
        offset,
        producer_ready,
    } = frame;
    ensure!(
        width > 0 && height > 0 && width <= 16384 && height <= 16384,
        "DMA-BUF dimensions invalid"
    );
    ensure!(
        matches!(
            texture_format,
            wgpu::TextureFormat::Bgra8Unorm | wgpu::TextureFormat::Rgba8Unorm
        ),
        "Unsupported DMA-BUF packing"
    );
    ensure!(stride > 0, "Invalid DMA-BUF layout/chunk");
    if !producer_ready {
        wait_producer(borrowed)?;
    }
    let fence_ms = started.elapsed().as_secs_f64() * 1000.0;
    let file = std::fs::File::from(borrowed.try_clone_to_owned()?);
    let metadata = file.metadata()?;
    let key = FrameKey {
        inode: metadata.ino(),
        dev: metadata.dev(),
        width,
        height,
        packing: vk_format(texture_format)?.as_raw() as u32,
        modifier,
        stride,
        offset,
    };
    let cached = frames.contains_key(&key);
    let import_started = Instant::now();
    if !cached {
        // A held Vulkan allocation keeps the DMA-BUF inode alive, so numeric FD
        // reuse cannot alias a stale cached image. Bound to four compositor buffers.
        if frames.len() >= 4 {
            frames.clear();
        }
        let duplicate: OwnedFd = file.into();

        let size = wgpu::Extent3d {
            width,
            height,
            depth_or_array_layers: 1,
        };
        let desc = wgpu::TextureDescriptor {
            label: Some("Imported screen frame"),
            size,
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: texture_format,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        };
        let hal_desc = wgpu::hal::TextureDescriptor {
            label: desc.label,
            size,
            mip_level_count: 1,
            sample_count: 1,
            dimension: desc.dimension,
            format: texture_format,
            usage: wgpu::TextureUses::RESOURCE | wgpu::TextureUses::COPY_SRC,
            memory_flags: wgpu::hal::MemoryFlags::empty(),
            view_formats: vec![],
        };
        // SAFETY: Same guarded device. Negotiated format/layout and live DMA-BUF FD.
        let hal = unsafe { device.as_hal::<wgpu::hal::api::Vulkan>() }.context("Not Vulkan")?;
        // SAFETY: HAL consumes only our duplicate; dimensions/format/modifier/plane
        // stride and offset are taken from this dequeued negotiated frame.
        let imported =
            unsafe { hal.texture_from_dmabuf_fd(duplicate, &hal_desc, modifier, stride, offset) }?;
        let raw_device = hal.raw_device().clone();
        let family = hal.queue_family_index();
        // SAFETY: We only reference the live image; HAL retains ownership until wrapping.
        let image = unsafe { imported.raw_handle() };
        drop(hal);
        if let Err(error) = transfer(
            device,
            queue,
            &raw_device,
            family,
            image,
            Transfer::InitialAcquire,
            batch_waits,
        ) {
            // SAFETY: Transfer never submitted work successfully, or waited for completion.
            let hal = unsafe { device.as_hal::<wgpu::hal::api::Vulkan>() }
                .context("Lost Vulkan device")?;
            // SAFETY: Unwrapped texture belongs to this device, never reached wgpu and is idle.
            unsafe { wgpu::hal::Device::destroy_texture(&*hal, imported) };
            return Err(error);
        }
        // SAFETY: Contents are producer-initialized, fence waited, ownership acquired
        // and layout explicitly transitioned to SHADER_READ_ONLY_OPTIMAL (=RESOURCE).
        let texture = unsafe {
            device.create_texture_from_hal::<wgpu::hal::api::Vulkan>(
                imported,
                &desc,
                wgpu::TextureUses::RESOURCE,
            )
        };
        frames.insert(
            key,
            CachedFrame {
                texture,
                image,
                raw_device,
                family,
            },
        );
    }
    let import_ms = import_started.elapsed().as_secs_f64() * 1000.0;
    let frame = frames
        .get(&key)
        .context("Missing imported frame cache entry")?;
    let acquire_started = Instant::now();
    if cached {
        transfer(
            device,
            queue,
            &frame.raw_device,
            frame.family,
            frame.image,
            Transfer::CachedAcquire,
            batch_waits,
        )?;
    }
    let acquire_ms = acquire_started.elapsed().as_secs_f64() * 1000.0;
    let result = run(&frame.texture);
    // The release submission's fence covers all earlier work on this queue.
    // Keep the old explicit completion check on errors and in the default path.
    // No PipeWire buffer can return before the release barrier's completed wait.
    if (!batch_waits || result.is_err())
        && device
            .poll(wgpu::PollType::Wait {
                submission_index: None,
                timeout: Some(Duration::from_secs(2)),
            })
            .is_err()
    {
        // This executable is capture-only. Kernel teardown is safer than letting
        // Buffer::drop requeue memory that may still be in use after a GPU hang.
        eprintln!("GPU completion failed; terminating the isolated capture probe");
        std::process::exit(2);
    }
    let release_started = Instant::now();
    if transfer(
        device,
        queue,
        &frame.raw_device,
        frame.family,
        frame.image,
        Transfer::Release,
        batch_waits,
    )
    .is_err()
    {
        eprintln!("Could not release foreign GPU ownership; terminating capture probe");
        std::process::exit(2);
    }
    let release_ms = release_started.elapsed().as_secs_f64() * 1000.0;
    *stages = serde_json::json!({"producer_fence_ms":fence_ms,"import_or_cache_ms":import_ms,"cache_hit":cached,"acquire_ms":acquire_ms,"release_ms":release_ms});
    result
}

#[derive(Clone, Copy)]
enum Transfer {
    InitialAcquire,
    CachedAcquire,
    Release,
}
impl Transfer {
    fn wait(self, batch: bool) -> bool {
        // Only a cached acquire may defer host completion. Initial imports keep
        // their original construction contract; release ALWAYS waits for GPU
        // completion before the compositor can reuse the memory.
        !batch || !matches!(self, Self::CachedAcquire)
    }
}

fn transfer(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    raw: &ash::Device,
    family: u32,
    image: vk::Image,
    transfer: Transfer,
    batch_waits: bool,
) -> Result<()> {
    let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor {
        label: Some("Foreign screen buffer ownership"),
    });
    // SAFETY: The callback only records a Vulkan barrier into this encoder's
    // currently open command buffer. It does not destroy/retain raw handles.
    // The image remains alive through submit and final release completion.
    unsafe {
        encoder.as_hal_mut::<wgpu::hal::api::Vulkan, _, _>(|encoder| {
            let encoder = encoder.expect("Vulkan command encoder");
            // SAFETY: Borrow only for recording; neither destroy nor retain handle.
            let command = encoder.raw_handle();
            let range = vk::ImageSubresourceRange::default()
                .aspect_mask(vk::ImageAspectFlags::COLOR)
                .level_count(1)
                .layer_count(1);
            let barrier = if !matches!(transfer, Transfer::Release) {
                vk::ImageMemoryBarrier::default()
                    .old_layout(vk::ImageLayout::GENERAL)
                    .new_layout(vk::ImageLayout::SHADER_READ_ONLY_OPTIMAL)
                    .src_queue_family_index(vk::QUEUE_FAMILY_FOREIGN_EXT)
                    .dst_queue_family_index(family)
                    .dst_access_mask(vk::AccessFlags::SHADER_READ)
            } else {
                vk::ImageMemoryBarrier::default()
                    .old_layout(vk::ImageLayout::SHADER_READ_ONLY_OPTIMAL)
                    .new_layout(vk::ImageLayout::GENERAL)
                    .src_queue_family_index(family)
                    .dst_queue_family_index(vk::QUEUE_FAMILY_FOREIGN_EXT)
                    .src_access_mask(vk::AccessFlags::SHADER_READ)
            }
            .image(image)
            .subresource_range(range);
            // SAFETY: External producer is complete; image layout, plane and paired
            // ownership states are checked by this module. ALL_COMMANDS scopes
            // cover same-queue work before/after this barrier even when its host
            // wait is deferred. Release completion is mandatory before requeue.
            // The guarded encoder is recording and on this device.
            raw.cmd_pipeline_barrier(
                command,
                vk::PipelineStageFlags::ALL_COMMANDS,
                vk::PipelineStageFlags::ALL_COMMANDS,
                vk::DependencyFlags::empty(),
                &[],
                &[],
                &[barrier],
            );
        });
    }
    // Submit through wgpu, which serializes access to the Vulkan queue. Never
    // call raw vkQueueSubmit alongside possible wgpu submissions.
    let index = queue.submit([encoder.finish()]);
    if transfer.wait(batch_waits)
        && device
            .poll(wgpu::PollType::Wait {
                submission_index: Some(index),
                timeout: Some(Duration::from_secs(2)),
            })
            .is_err()
    {
        eprintln!("Vulkan ownership transfer failed; terminating isolated capture probe");
        std::process::exit(2);
    }
    Ok(())
}

#[cfg(test)]
mod ownership_tests {
    use super::Transfer;
    #[test]
    fn only_cached_acquire_can_defer_completion_never_import_or_release() {
        for batch in [false, true] {
            assert!(Transfer::InitialAcquire.wait(batch));
            assert!(Transfer::Release.wait(batch));
        }
        assert!(Transfer::CachedAcquire.wait(false));
        assert!(!Transfer::CachedAcquire.wait(true));
    }
}
