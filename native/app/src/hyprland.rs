//! Identify a live Hyprland session through its own IPC socket.
//!
//! A KWin bus name alone does not prove the desktop is Plasma: a nested or
//! virtual `kwin_wayland` started inside Hyprland (for example a test display)
//! can own `org.kde.KWin` on the same session bus. The Hyprland instance this
//! process belongs to answers on the socket named by its environment, so a
//! reply from it is the stronger signal. A stale variable without a live
//! socket never selects Hyprland.
use std::{
    io::{Read, Write},
    os::unix::net::UnixStream,
    path::PathBuf,
    time::Duration,
};

fn socket() -> Option<PathBuf> {
    let signature = std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE")?;
    let runtime = std::env::var_os("XDG_RUNTIME_DIR")?;
    let signature = PathBuf::from(signature);
    // A signature is one path component; never follow a crafted path.
    let mut components = signature.components();
    if !matches!(
        (components.next(), components.next()),
        (Some(std::path::Component::Normal(_)), None)
    ) {
        return None;
    }
    Some(
        PathBuf::from(runtime)
            .join("hypr")
            .join(signature)
            .join(".socket.sock"),
    )
}

/// The running Hyprland version, if this process belongs to a live instance.
pub fn version() -> Option<String> {
    let mut stream = UnixStream::connect(socket()?).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(2))).ok()?;
    stream
        .set_write_timeout(Some(Duration::from_secs(2)))
        .ok()?;
    stream.write_all(b"j/version").ok()?;
    let mut reply = String::new();
    stream.take(65_536).read_to_string(&mut reply).ok()?;
    parse_version(&reply)
}

pub fn parse_version(reply: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(reply).ok()?;
    value["version"]
        .as_str()
        .or_else(|| value["tag"].as_str())
        .map(str::to_owned)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn version_reply_is_parsed_from_ipc_json() {
        assert_eq!(
            parse_version(r#"{"branch":"v0.57.2","version":"0.57.2","tag":"v0.57.2"}"#).as_deref(),
            Some("0.57.2")
        );
        assert_eq!(
            parse_version(r#"{"tag":"v0.57.1"}"#).as_deref(),
            Some("v0.57.1")
        );
        assert_eq!(parse_version("unknown request"), None);
        assert_eq!(parse_version(r#"{"version":57}"#), None);
    }
}
