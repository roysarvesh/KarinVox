use crate::traits::OsCaptureInputBundle;

#[cfg(target_os = "macos")]
pub mod macos;

#[cfg(target_os = "windows")]
pub mod windows;

#[cfg(target_os = "linux")]
pub mod linux;

/// Creates the default OS capture/input driver bundle for the current target platform.
///
/// On unsupported targets this falls back to deterministic mock drivers so builds
/// remain clean across headless CI environments.
pub fn create_default_bundle() -> OsCaptureInputBundle {
    #[cfg(target_os = "macos")]
    {
        macos::create_bundle()
    }
    #[cfg(target_os = "windows")]
    {
        windows::create_bundle()
    }
    #[cfg(target_os = "linux")]
    {
        linux::create_bundle()
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    {
        tracing::warn!("Unsupported target OS; returning deterministic mock capture/input bundle");
        crate::mock::create_mock_bundle()
    }
}
