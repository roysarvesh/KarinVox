# LocalDive Rust Crates

All crates inherit workspace version `1.0.0` from the root `Cargo.toml` and enforce strict zero-telemetry, loopback-only defaults.

| Crate | Purpose | Key Modules |
|---|---|---|
| `core-contracts` | Locked data contracts, coordinate/HiDPI math, IPC event envelope, `LocalDiveError` | `coordinates.rs`, `error.rs`, `grounding.rs`, `ipc.rs` |
| `os-capture-input` | Hardware-abstracted capture, audio, input, permissions, and A11y traits with deterministic CI mocks | `traits.rs`, `diff.rs`, `privacy.rs`, `mock.rs`, `platform/{macos,windows,linux}.rs` |
| `safety-guard` | P0 safety layer enforcing air-gap, prompt-injection defense, kill switch, and tamper-evident audit logs | `airgap.rs`, `injection.rs`, `killswitch.rs`, `audit.rs` |
| `local-inference` | Loopback VLM, STT, TTS adapters and Two-Tier Hybrid Grounding router (VLM + A11y fusion/fallback) | `vlm.rs`, `stt.rs`, `tts.rs`, `router.rs` |

## Feature Flags (`os-capture-input`)
Native OS bindings are opt-in (`native-macos`, `native-windows`, `native-linux`) so default workspace checks and headless CI tests run cleanly without platform SDKs or hardware.

## Running Tests (Rust Toolchain Required)
```bash
cargo check --workspace
cargo test --workspace --exclude localdive-desktop
```
