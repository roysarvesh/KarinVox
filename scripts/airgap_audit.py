#!/usr/bin/env python3
"""Static Air-Gap & Zero-Telemetry Auditor for LocalDive.

Scans the repository using Python 3.10 stdlib only and fails (exit code 1) if any
unauthorized external HTTP(S) URL, cloud AI API host, or telemetry SDK usage is found.

Allowlist policy (strict and explicit):
  1. Strict loopback URLs: http://127.0.0.1, http://localhost, http://[::1]
  2. Root Cargo.toml metadata line: repository = "https://localhost/localdive"
  3. JSON Schema draft URI in packages/contracts/schemas/*.schema.json:
       "$schema": "https://json-schema.org/draft/2020-12/schema"
  4. Synthetic RFC-2606 .invalid / obfuscated loopback / RFC-1918 negative test
     fixtures ONLY inside explicit test/doc-comment verification files:
       - crates/safety-guard/src/airgap.rs
       - crates/safety-guard/src/injection.rs
       - crates/local-inference/src/stt.rs
       - crates/local-inference/src/vlm.rs
       - tests/test_contracts_and_security.py
"""

from __future__ import annotations

import pathlib
import re
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

SKIP_DIRS = {".git", "target", "node_modules", "__pycache__"}
SKIP_FILES = {"scripts/airgap_audit.py"}
BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".icns",
    ".svgz",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".onnx",
    ".gguf",
    ".bin",
    ".dmg",
    ".msi",
    ".exe",
    ".deb",
    ".AppImage",
    ".zip",
    ".tar",
    ".gz",
    ".pdf",
}

URL_RE = re.compile(
    r"https?://(?:\[[0-9a-fA-F:.]+\][^\s\"'`<>),;\\]*|[^\s\"'`<>),;\]\\]+)",
    re.IGNORECASE,
)

LOOPBACK_PREFIXES = (
    "http://127.0.0.1",
    "http://localhost",
    "http://[::1]",
)

NEGATIVE_TEST_FILES = {
    "crates/safety-guard/src/airgap.rs",
    "crates/safety-guard/src/injection.rs",
    "crates/local-inference/src/stt.rs",
    "crates/local-inference/src/vlm.rs",
    "tests/test_contracts_and_security.py",
}

CLOUD_AI_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.cohere.ai",
    "api.mistral.ai",
    "api.together.xyz",
    "api.groq.com",
    "openrouter.ai",
    "huggingface.co",
    "api-inference.huggingface.co",
    "bedrock-runtime.",
    "openai.azure.com",
)

TELEMETRY_PATTERNS = (
    ("sentry_sdk", re.compile(r"\b(sentry[-_]?sdk|@sentry/|sentry\.io|init_sentry)\b", re.IGNORECASE)),
    ("posthog", re.compile(r"\b(posthog[-_a-z]*|app\.posthog\.com)\b", re.IGNORECASE)),
    ("mixpanel", re.compile(r"\b(mixpanel[-_a-z]*|api\.mixpanel\.com)\b", re.IGNORECASE)),
    ("amplitude", re.compile(r"\b(amplitude[-_a-z]*|api\.amplitude\.com)\b", re.IGNORECASE)),
    ("segment_analytics", re.compile(r"\b(@segment/|analytics\.segment\.io|segment\.io)\b", re.IGNORECASE)),
    ("google_analytics", re.compile(r"\b(google-analytics\.com|googletagmanager\.com|gtag\s*\()", re.IGNORECASE)),
    ("telemetry_send", re.compile(r"\b(send_telemetry|report_telemetry|upload_telemetry|telemetry_endpoint)\b", re.IGNORECASE)),
)


def is_allowlisted_url(rel_path: str, line: str, url: str) -> str | None:
    url_lower = url.lower()

    # Category 1: Strict loopback URLs (exact scheme http:// and loopback host boundary)
    for prefix in LOOPBACK_PREFIXES:
        if url_lower == prefix or (
            url_lower.startswith(prefix)
            and url_lower[len(prefix)] in (":", "/", "?", "#", "*")
        ):
            # Reject userinfo spoofing even if prefix matches (e.g., http://127.0.0.1@evil)
            authority_part = url_lower[len("http://") :].split("/", 1)[0].split("?", 1)[0]
            if "@" in authority_part or "%" in authority_part or "\\" in authority_part:
                break
            return "loopback"

    # Category 2: Cargo.toml workspace metadata placeholder
    if rel_path == "Cargo.toml" and url_lower == "https://localhost/localdive" and "repository" in line:
        return "cargo_metadata"

    # Category 3: JSON Schema draft identifier (non-fetched URI)
    if (
        rel_path.startswith("packages/contracts/schemas/")
        and rel_path.endswith(".schema.json")
        and '"$schema"' in line
        and url == "https://json-schema.org/draft/2020-12/schema"
    ):
        return "json_schema_id"

    # Category 4: Synthetic negative test vectors inside dedicated unit tests / docstrings
    if rel_path in NEGATIVE_TEST_FILES:
        if "blocked.example.invalid" in url_lower:
            return "negative_test_fixture"
        # airgap.rs & test_contracts_and_security.py explicitly enumerate parser bypass cases
        if rel_path in (
            "crates/safety-guard/src/airgap.rs",
            "tests/test_contracts_and_security.py",
        ) and any(
            marker in url_lower
            for marker in (
                "http://user:pass@127.0.0.1",
                "http://@127.0.0.1",
                "http://127.0.0.1.",
                "http://localhost.",
                "http://[::1].",
                "http://0x7f000001",
                "http://2130706433",
                "http://0177",
                "http://127.1",
                "http://0.0.0.0",
                "http://[::]",
                "http://[::ffff:127.0.0.1]",
                "http://[0:0:0:0:0:0:0:1]",
                "http://127.0.0.1%2e0.0.1",
                "http://localhost\\",
                "https://127.0.0.1",
                "http://192.168.",
                "http://10.0.0.",
            )
        ):
            return "negative_test_fixture"

    # Bare doc-comment syntax explanation in airgap.rs (e.g. `http://`, `http://127.0.0.1@other`)
    if rel_path == "crates/safety-guard/src/airgap.rs" and url_lower in (
        "http://",
        "http://user@host",
        "http://127.0.0.1@other",
    ):
        return "negative_test_fixture"

    # Safe literal check inside test_contracts_and_security.py asserting loopback allowlist
    if rel_path == "tests/test_contracts_and_security.py" and url_lower == "http://127.0.0.1:":
        return "loopback"

    return None


def scan_repo() -> tuple[int, dict[str, int], list[str]]:
    scanned_files = 0
    allowlist_counts: dict[str, int] = {}
    violations: list[str] = []

    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        rel_str = rel.as_posix()
        if rel_str in SKIP_FILES:
            continue
        if path.suffix in BINARY_SUFFIXES:
            continue

        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        scanned_files += 1
        for lineno, line in enumerate(content.splitlines(), start=1):
            # 1. Check all HTTP(S) URLs
            for match in URL_RE.finditer(line):
                url = match.group(0).rstrip(".,;:")
                # Strip literal printf newline escapes like http://127.0.0.1:8080\n
                if url.endswith(("\\n", "\\r", "\\t")):
                    url = url[:-2]
                reason = is_allowlisted_url(rel_str, line, url)
                if reason:
                    allowlist_counts[reason] = allowlist_counts.get(reason, 0) + 1
                else:
                    violations.append(f"{rel_str}:{lineno}: unauthorized URL: {url}")

            # 2. Check cloud AI API hosts
            line_lower = line.lower()
            for host in CLOUD_AI_HOSTS:
                if host in line_lower:
                    violations.append(f"{rel_str}:{lineno}: cloud AI host reference: {host}")

            # 3. Check telemetry SDKs / analytics / send calls
            for label, rx in TELEMETRY_PATTERNS:
                m = rx.search(line)
                if m:
                    # Allow explicit negative test assertion string in test_contracts_and_security.py
                    violations.append(
                        f"{rel_str}:{lineno}: telemetry/analytics pattern ({label}): {m.group(0)}"
                    )

    return scanned_files, allowlist_counts, violations


def main() -> int:
    scanned_files, allowlist_counts, violations = scan_repo()
    print(f"LocalDive Air-Gap Audit scanned {scanned_files} files under {REPO_ROOT}")
    if allowlist_counts:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(allowlist_counts.items()))
        print(f"Allowlisted entries: {summary}")
    else:
        print("Allowlisted entries: none")

    if violations:
        print(f"FAIL: {len(violations)} violation(s) found:")
        for v in violations:
            print(f"  - {v}")
        return 1

    print("PASS: 0 violations found (100% air-gapped & zero telemetry).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
