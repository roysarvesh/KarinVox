# Offline Model Packs

LocalDive decouples heavy model weights from the desktop installer so base packages remain under `50MB`. All packs are described in [MANIFEST.sha256.json](MANIFEST.sha256.json) conforming to `packages/contracts/schemas/model-manifest.schema.json`.

## Tiers
| Tier | Target Hardware | Included Roles |
|---|---|---|
| `eco-cpu` | CPU-only / 8 GB RAM | Compact VLM (`qwen2.5-vl-3b-q4`), `whisper-base.en`, `piper-en-lessac-low` |
| `balanced-8gb` | 8 GB VRAM / 16 GB RAM | `qwen2.5-vl-7b-q4`, `whisper-small.en`, `piper-en-lessac-medium` |
| `pro-16gb` | 16 GB+ VRAM / 32 GB RAM | `qwen2.5-vl-7b-q8`, `whisper-medium.en`, `piper-en-amy-medium` |

## Default Local Loopback Endpoints
- **Ollama VLM:** `http://127.0.0.1:11434/api/generate`
- **llama.cpp VLM:** `http://127.0.0.1:8080/v1/chat/completions`
- **whisper.cpp STT:** `http://127.0.0.1:8090/inference`
- **faster-whisper STT:** `http://127.0.0.1:8091/transcribe`
- **TTS:** Local offline subprocess (`piper` or `espeak-ng`)

## Verifying Offline Packs
```bash
# macOS / Linux
./scripts/setup_offline.sh auto

# Windows (PowerShell)
.\scripts\setup_offline.ps1 -Pack auto
```

> **Note:** `MANIFEST.sha256.json` ships with placeholder SHA-256 digests (`-placeholder-pin-on-offline-build`). Pin actual digests when assembling real offline model archives. Large binary weights (`.gguf`, `.bin`, `.onnx`, `.safetensors`) are excluded by `.gitignore`.
