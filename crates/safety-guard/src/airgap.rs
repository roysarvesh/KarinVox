use core_contracts::{LocalDiveError, Result};
use url::Url;

/// Only plain HTTP on exact loopback addresses is permitted for local runtime RPC.
pub const ALLOWED_SCHEME: &str = "http";

/// Exact loopback host allowlist. Trailing dots, hex/octal/integer encodings,
/// wildcard addresses (0.0.0.0 / ::), and IPv4-mapped IPv6 forms are rejected.
pub const ALLOWED_LOOPBACK_HOSTS: &[&str] = &["127.0.0.1", "localhost", "::1", "[::1]"];

/// Air-gap enforcement guard blocking all non-loopback network targets by construction.
///
/// There are zero cloud fallbacks, proxy overrides, or telemetry endpoints.
pub struct AirGapGuard;

impl AirGapGuard {
    /// Validates that `raw` is a syntactically strict `http://` URL pointing directly
    /// to an exact loopback host (`127.0.0.1`, `::1`, `[::1]`, or `localhost`).
    ///
    /// Rejects:
    /// - Non-`http` schemes (`https`, `ws`, `wss`, `ftp`, `file`, `data`, etc.)
    /// - Non-loopback hostnames or public/private LAN IP addresses
    /// - Userinfo spoofing (`http://user@host`, `http://127.0.0.1@other`)
    /// - Trailing-dot DNS tricks (`localhost.`, `127.0.0.1.`)
    /// - DNS-rebinding / numeric IP literal obfuscations (`0x7f000001`, `2130706433`,
    ///   `0177.0.0.1`, `127.1`, `[::ffff:127.0.0.1]`, `[0:0:0:0:0:0:0:1]`)
    /// - Backslashes, whitespace, control characters, or percent-encoding in the authority
    pub fn validate_loopback_url(raw: &str) -> Result<Url> {
        let violation = || LocalDiveError::AirGapViolation {
            attempted_url: raw.to_string(),
        };

        let trimmed = raw.trim();
        if trimmed.is_empty() || trimmed != raw {
            return Err(violation());
        }

        // Reject control characters, whitespace, or backslashes before parsing
        // to eliminate parser differential tricks.
        if raw.chars().any(|c| c.is_control() || c.is_whitespace() || c == '\\') {
            return Err(violation());
        }

        // Check raw scheme prefix strictly (must be `http://`, case-insensitive check
        // happens on the parsed URL as well).
        let after_scheme = raw
            .strip_prefix("http://")
            .or_else(|| {
                let bytes = raw.as_bytes();
                if bytes.len() >= 7 && bytes[..7].eq_ignore_ascii_case(b"http://") {
                    Some(&raw[7..])
                } else {
                    None
                }
            })
            .ok_or_else(violation)?;

        // Extract raw authority segment prior to path/query/fragment.
        let authority_end = after_scheme
            .find(['/', '?', '#'])
            .unwrap_or(after_scheme.len());
        let raw_authority = &after_scheme[..authority_end];
        if raw_authority.is_empty() {
            return Err(violation());
        }

        // Block userinfo spoofing (`user@host`, empty `@host`, etc.) and percent-encoding
        // in the authority segment.
        if raw_authority.contains('@') || raw_authority.contains('%') {
            return Err(violation());
        }

        // Extract the exact raw host before `url::Url::parse` can normalize hex, octal,
        // decimal-integer, or shorthand IPv4 literals into `127.0.0.1`.
        let (raw_host, raw_port) = split_raw_authority(raw_authority).ok_or_else(violation)?;
        let raw_host_lower = raw_host.to_ascii_lowercase();

        // Raw authority must use exact literal form: `127.0.0.1`, `localhost`, or `[::1]`.
        if !matches!(raw_host_lower.as_str(), "127.0.0.1" | "localhost" | "[::1]") {
            return Err(violation());
        }

        // Validate optional explicit port (digits only, 1..=65535).
        if let Some(port_str) = raw_port {
            if port_str.is_empty() || !port_str.bytes().all(|b| b.is_ascii_digit()) {
                return Err(violation());
            }
            let port_val: u16 = port_str.parse().map_err(|_| violation())?;
            if port_val == 0 {
                return Err(violation());
            }
        }

        // Parse with the `url` crate and re-verify normalized invariants.
        let parsed = Url::parse(raw).map_err(|_| violation())?;

        if parsed.scheme() != ALLOWED_SCHEME {
            return Err(violation());
        }
        if !parsed.username().is_empty() || parsed.password().is_some() {
            return Err(violation());
        }
        let host = parsed.host_str().ok_or_else(violation)?;
        if !ALLOWED_LOOPBACK_HOSTS.contains(&host.to_ascii_lowercase().as_str()) {
            return Err(violation());
        }

        Ok(parsed)
    }

    /// Re-validates an already parsed `Url` against loopback air-gap rules.
    pub fn validate_parsed_url(url: &Url) -> Result<()> {
        Self::validate_loopback_url(url.as_str()).map(|_| ())
    }

    /// Convenience boolean predicate for loopback checks.
    pub fn is_loopback_url(raw: &str) -> bool {
        Self::validate_loopback_url(raw).is_ok()
    }
}

/// Splits a raw `host[:port]` authority string without normalizing IP literals.
fn split_raw_authority(authority: &str) -> Option<(&str, Option<&str>)> {
    if authority.starts_with('[') {
        let close = authority.find(']')?;
        let host = &authority[..=close];
        let rest = &authority[close + 1..];
        if rest.is_empty() {
            Some((host, None))
        } else if let Some(port) = rest.strip_prefix(':') {
            Some((host, Some(port)))
        } else {
            None
        }
    } else if let Some(colon) = authority.find(':') {
        let host = &authority[..colon];
        let port = &authority[colon + 1..];
        // Reject extra colons outside brackets (unbracketed IPv6 ambiguity).
        if port.contains(':') {
            return None;
        }
        Some((host, Some(port)))
    } else {
        Some((authority, None))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allows_strict_loopback_endpoints() {
        let valid = [
            "http://127.0.0.1:11434/api/generate",
            "http://127.0.0.1:8080/v1/chat/completions",
            "http://localhost:11434/api/generate",
            "http://LOCALHOST:8090/inference",
            "http://[::1]:8090/inference",
            "http://127.0.0.1",
            "http://localhost/",
            "http://[::1]",
        ];
        for url in valid {
            assert!(
                AirGapGuard::validate_loopback_url(url).is_ok(),
                "expected allowed loopback URL: {url}"
            );
        }
    }

    #[test]
    fn blocks_external_and_spoofed_urls() {
        let blocked = [
            "",
            "   ",
            "http://blocked.example.invalid/v1/chat",
            "https://blocked.example.invalid/v1/chat",
            "https://127.0.0.1:11434/api/generate",
            "ws://127.0.0.1:8080/stream",
            "wss://localhost:8080/stream",
            "ftp://127.0.0.1/file",
            "file:///etc/passwd",
            "data:text/plain,hello",
            "http://127.0.0.1@blocked.example.invalid/api",
            "http://user:pass@127.0.0.1:11434/api",
            "http://@127.0.0.1:11434/api",
            "http://localhost.:11434/api",
            "http://127.0.0.1.:11434/api",
            "http://[::1].:11434/api",
            "http://localhost.blocked.example.invalid:11434/api",
            "http://127.0.0.1.blocked.example.invalid/api",
            "http://0x7f000001:11434/api",
            "http://2130706433:11434/api",
            "http://0177.0.0.1:11434/api",
            "http://017700000001:11434/api",
            "http://127.1:11434/api",
            "http://0.0.0.0:11434/api",
            "http://[::]:11434/api",
            "http://[::ffff:127.0.0.1]:11434/api",
            "http://[0:0:0:0:0:0:0:1]:11434/api",
            "http://127.0.0.1%2e0.0.1:11434/api",
            "http://localhost\\@blocked.example.invalid/api",
            "http://127.0.0.1:0/api",
            "http://127.0.0.1:99999/api",
            " http://127.0.0.1:11434/api",
            "http://127.0.0.1:11434/api\n",
            "http://192.168.1.10:11434/api",
            "http://10.0.0.1:11434/api",
        ];
        for url in blocked {
            let err = AirGapGuard::validate_loopback_url(url)
                .expect_err(&format!("expected URL to be blocked: {url:?}"));
            assert!(
                matches!(err, LocalDiveError::AirGapViolation { .. }),
                "expected AirGapViolation for {url:?}, got {err:?}"
            );
        }
    }
}
