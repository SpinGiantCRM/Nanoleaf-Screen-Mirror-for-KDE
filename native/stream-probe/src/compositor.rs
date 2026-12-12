//! Per-compositor stream colour contracts. Each branch is enabled only for the
//! compositor family whose portal output was validated; see
//! docs/KWIN_6_8_COMPATIBILITY.md and docs/HYPRLAND_COMPATIBILITY.md.
//!
//! Detection and the verified version ranges come from pellicle's quirk table
//! (KWin 6.7.0-6.7.49 and 6.8.0-6.8.49, Hyprland 0.57.x). A live Hyprland
//! instance wins over a KWin bus name, so a nested or virtual KWin started
//! inside Hyprland never selects the KWin contract.
use anyhow::{bail, ensure, Result};
use pellicle_capture::quirks::{Family, Quirks, System, Table};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Compositor {
    /// KWin 6.7/6.8: ARGB8888, untagged, sRGB-labelled SDR render target.
    KWin,
    /// Hyprland 0.57 with xdg-desktop-portal-hyprland: ARGB8888, untagged,
    /// SDR sRGB-encoded composition even when the output runs HDR (PQ).
    /// Implicit synchronisation only; xdph offers no SyncTimeline buffers.
    Hyprland,
}

/// The running compositor and its quirks, if its colour contract is verified.
pub fn detect() -> Result<(Compositor, Quirks)> {
    let table = Table::load();
    for warning in &table.warnings {
        eprintln!("Ignoring the pellicle quirk override: {warning}");
    }
    contract(&System::detect(), &table)
}

fn contract(system: &System, table: &Table) -> Result<(Compositor, Quirks)> {
    let quirks = table.resolve(system);
    let version = system
        .compositor
        .version
        .as_deref()
        .unwrap_or("an unknown version");
    let compositor = match system.compositor.family {
        Family::KWin => {
            ensure!(
                quirks.colour_contract_verified,
                "Stream colour contract is verified for KWin 6.7/6.8; running {version}. Select KWin ScreenShot2 until this compositor contract is verified"
            );
            Compositor::KWin
        }
        Family::Hyprland => {
            ensure!(
                quirks.colour_contract_verified,
                "Stream colour contract is verified for Hyprland 0.57; running {version}. Re-run the stream probe on this release before enabling it"
            );
            Compositor::Hyprland
        }
        Family::Other(_) => bail!(
            "Stream colour contract is verified only for KWin 6.7/6.8 and Hyprland 0.57; no supported compositor is running"
        ),
    };
    Ok((compositor, quirks))
}

#[cfg(test)]
mod tests {
    use super::*;
    use pellicle_capture::quirks::Compositor as Running;

    fn system(family: Family, version: Option<&str>) -> System {
        System {
            compositor: Running {
                family,
                version: version.map(str::to_owned),
            },
            gpu_vendor: None,
        }
    }
    fn verified(family: Family, version: &str) -> bool {
        contract(&system(family, Some(version)), &Table::builtin()).is_ok()
    }

    #[test]
    fn compositor_contract_allows_only_researched_release_families() {
        for version in ["6.7.5", "6.7.5-3.1", "6.8.0", "6.8.1", " 6.8.0 "] {
            assert!(verified(Family::KWin, version), "{version}");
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
            assert!(!verified(Family::KWin, version), "{version}");
        }
    }
    #[test]
    fn hyprland_contract_allows_only_the_probed_family() {
        for version in ["0.57.2", "v0.57.2", "0.57.0", " 0.57.3 ", "0.57.2-1"] {
            assert!(verified(Family::Hyprland, version), "{version}");
        }
        for version in [
            "", "0.56.9", "0.58.0", "1.0.0", "0.57", "0.57.", "0.57.x", "0.570.1", "57.2",
        ] {
            assert!(!verified(Family::Hyprland, version), "{version}");
        }
    }
    #[test]
    fn unknown_compositor_or_version_is_refused() {
        assert!(!verified(Family::Other("GNOME".into()), "47.0.0"));
        assert!(contract(&system(Family::Hyprland, None), &Table::builtin()).is_err());
        assert!(contract(&system(Family::KWin, None), &Table::builtin()).is_err());
    }
    #[test]
    fn only_kwin_offers_explicit_sync() {
        let explicit = |family| {
            Table::builtin()
                .resolve(&system(family, None))
                .explicit_sync
        };
        assert!(explicit(Family::KWin));
        assert!(!explicit(Family::Hyprland));
    }
    #[test]
    fn token_names_keep_the_existing_grants() {
        let tokens =
            pellicle_capture::tokens::TokenStore::named("/grants", crate::application::token_name);
        let path = |family| {
            let quirks = Table::builtin().resolve(&system(family, None));
            tokens.file(&quirks.token_name).path().to_owned()
        };
        assert_eq!(
            path(Family::KWin),
            std::path::Path::new("/grants/portal-token")
        );
        assert_eq!(
            path(Family::Hyprland),
            std::path::Path::new("/grants/portal-token-hyprland")
        );
    }
}
