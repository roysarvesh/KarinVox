#!/usr/bin/env python3
"""Generate or pin real SHA-256 digests in models/MANIFEST.sha256.json.

Used by `.github/workflows/release.yml` and local pack builders to eliminate
placeholder digests before publishing `karinvox-models-lite` release archives.

Python 3.10 stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
from datetime import datetime, timezone
from typing import Any


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_manifest(models_dir: pathlib.Path, out_path: pathlib.Path, pack_id: str, tier: str) -> dict[str, Any]:
    weight_suffixes = {".gguf", ".bin", ".onnx", ".safetensors"}
    entries: list[dict[str, Any]] = []
    total_mb = 0.0

    for item in sorted(models_dir.iterdir()):
        if not item.is_file() or item.suffix.lower() not in weight_suffixes:
            continue
        size_mb = max(1, round(item.stat().st_size / (1024 * 1024), 1))
        name_lower = item.name.lower()
        if "whisper" in name_lower or "ggml-" in name_lower:
            role, runtime = "stt", "whisper_cpp"
        elif "piper" in name_lower or item.suffix.lower() == ".onnx":
            role, runtime = "tts", "piper"
        else:
            role, runtime = "vlm", "llama_cpp"

        entries.append(
            {
                "role": role,
                "name": item.stem,
                "filename": item.name,
                "runtime": runtime,
                "size_mb": size_mb,
                "sha256": sha256_file(item),
            }
        )
        total_mb += size_mb

    manifest = {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packs": [
            {
                "id": pack_id,
                "tier": tier,
                "min_ram_gb": 8,
                "min_vram_gb": 0,
                "total_size_mb": round(total_mb, 1),
                "models": entries,
            }
        ]
        if entries
        else [],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate real SHA-256 model manifest for KarinVox")
    parser.add_argument("--models-dir", required=True, help="Directory containing model weight files")
    parser.add_argument("--out", required=True, help="Output manifest JSON path")
    parser.add_argument("--pack-id", default="karinvox-models-lite", help="Pack identifier")
    parser.add_argument("--tier", default="eco-cpu", choices=("eco-cpu", "balanced-8gb", "pro-16gb"))
    args = parser.parse_args()

    models_dir = pathlib.Path(args.models_dir)
    if not models_dir.is_dir():
        print(f"ERROR: models dir not found: {models_dir}", file=sys.stderr)
        return 1

    manifest = generate_manifest(models_dir, pathlib.Path(args.out), args.pack_id, args.tier)
    count = sum(len(p["models"]) for p in manifest["packs"])
    print(f"Generated {args.out} with {count} pinned model digest(s) (pack={args.pack_id}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
