//! Per-compositor stream colour contracts. Each branch is enabled only for the
//! compositor family whose portal output was validated; see
//! docs/KWIN_6_8_COMPATIBILITY.md and docs/HYPRLAND_COMPATIBILITY.md.
use anyhow::{ensure, Context, Result};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Compositor {
    /// KWin 6.7/6.8: ARGB8888, untagged, sRGB-labelled SDR render target.
    KWin,
    /// Hyprland 0.57 with xdg-desktop-portal-hyprland: ARGB8888, untagged,
    /// SDR sRGB-encoded composition even when the output runs HDR (PQ).
    /// Implicit synchronisation only; xdph offers no SyncTimeline buffers.
    Hyprland,
}

impl Compositor {
    pub fn supports_explicit_sync(self) -> bool {
        matches!(self, Self::KWin)
    }
}

pub fn verified_kwin_family(version: &str) -> bool {
    // Exact 6.7.5/6.8.0 upstream paths use an ARGB8888 source and the same
    // sRGB-labelled SDR render target. Per-frame format/colour guards remain.
    // See docs/KWIN_6_8_COMPATIBILITY.md for source and live validation limits.
    let core = version.trim().split('-').next().unwrap_or_default();
    let parts: Vec<_> = core.split('.').collect();
    matches!(parts.as_slice(),["6","7"|"8",patch] if patch.parse::<u16>().is_ok_and(|value| value < 50))
}

pub fn verified_hyprland_family(version: &str) -> bool {
    // Live-validated on 0.57.2 with xdph 1.5.0 under `cm = "hdr"`: SDR sRGB
    // bytes are returned unchanged. A later family must be re-probed first.
    let core = version.trim().trim_start_matches('v');
    let core = core.split(['-', '+']).next().unwrap_or_default();
    let parts: Vec<_> = core.split('.').collect();
    matches!(parts.as_slice(), ["0", "57", patch] if patch.parse::<u16>().is_ok())
}

fn kwin_version(connection: &zbus::blocking::Connection) -> Result<String> {
    let kwin = zbus::blocking::Proxy::new(connection, "org.kde.KWin", "/KWin", "org.kde.KWin")?;
    let info: String = kwin.call("supportInformation", &())?;
    info.lines()
        .find_map(|l| l.strip_prefix("KWin version: "))
        .map(str::to_owned)
        .context("Cannot establish KWin colour contract")
}

/// The live Hyprland instance this worker belongs to is checked first: a
/// nested or virtual KWin started inside Hyprland can own `org.kde.KWin` on
/// the same bus, and must not select the KWin contract. Under Plasma there is
/// no live Hyprland socket, so KWin keeps its original checks and errors.
pub fn detect(connection: &zbus::blocking::Connection) -> Result<Compositor> {
    if let Some(version) = nanoleaf_native::hyprland::version() {
        ensure!(
            verified_hyprland_family(&version),
            "Stream colour contract is verified for Hyprland 0.57; running {version}. Re-run the stream probe on this release before enabling it"
        );
        return Ok(Compositor::Hyprland);
    }
    let bus = zbus::blocking::fdo::DBusProxy::new(connection)?;
    // A failed query is an error, never "not KWin": on Plasma it must not
    // fall through to another compositor contract.
    let kwin_running = bus
        .name_has_owner(zbus::names::BusName::try_from("org.kde.KWin")?)
        .context("Cannot query the session bus for KWin")?;
    if kwin_running {
        let version = kwin_version(connection)?;
        ensure!(
            verified_kwin_family(&version),
            "Stream colour contract is verified for KWin 6.7/6.8; running {version}. Select KWin ScreenShot2 until this compositor contract is verified"
        );
        return Ok(Compositor::KWin);
    }
    anyhow::bail!(
        "Stream colour contract is verified only for KWin 6.7/6.8 and Hyprland 0.57; no supported compositor is running"
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compositor_contract_allows_only_researched_release_families() {
        for version in ["6.7.5", "6.7.5-3.1", "6.8.0", "6.8.1", " 6.8.0 "] {
            assert!(verified_kwin_family(version), "{version}");
        }
        for version in [
            "",
            "6.6.5",
            "6.9.0",
            "7.0.0",
            "6.8",
            "6.8.",
            "6.8.90.1",
            "6.8.80",
            "6.8.90",
            "6.7.80",
            "6.8.not-a-release",
            "6.80.0",
        ] {
            assert!(!verified_kwin_family(version), "{version}");
        }
    }
    #[test]
    fn hyprland_contract_allows_only_the_probed_family() {
        for version in ["0.57.2", "v0.57.2", "0.57.0", " 0.57.3 ", "0.57.2-1"] {
            assert!(verified_hyprland_family(version), "{version}");
        }
        for version in [
            "", "0.56.9", "0.58.0", "1.0.0", "0.57", "0.57.", "0.57.x", "0.570.1", "57.2",
        ] {
            assert!(!verified_hyprland_family(version), "{version}");
        }
    }
    #[test]
    fn only_kwin_offers_explicit_sync() {
        assert!(Compositor::KWin.supports_explicit_sync());
        assert!(!Compositor::Hyprland.supports_explicit_sync());
    }
}
