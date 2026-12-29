# Scribe

**Your voice, written locally.**

Scribe is a private, local-first voice-to-cursor dictation tool designed to run offline on CPU without a dedicated GPU, cloud API, or telemetry.

> **Current status:** Milestone 1 (Headless CLI foundation and offline local WAV transcription). Live microphone capture, hotkeys, safe cursor paste, local WebSocket IPC, and the desktop overlay are planned for Milestones 2-6.

## Platform Matrix

| Platform | Role | M1 Status |
| :--- | :--- | :--- |
| Windows 11 (x86-64, Python 3.12) | Primary | Implemented; verify locally |
| Apple Silicon macOS (Python 3.12) | Secondary | Core CLI portable; native adapters in M5 |
| Linux (x86-64, Python 3.12) | CI / Dev | Unit & wheel checks in CI |

## Quick Start (Windows 11 PowerShell)

### 1. Core-only install (no ML packages or models downloaded)

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install .

scribe --version
scribe config validate
scribe models list
scribe doctor
~~~

### 2. Enable offline CPU transcription (Scribe Lite)

~~~powershell
python -m pip install ".[whispercpp]"

Invoke-WebRequest `
  -Uri "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en-q5_1.bin" `
  -OutFile "$env:TEMP\ggml-tiny.en-q5_1.bin"

scribe models import whisper-tiny-en-q5_1 "$env:TEMP\ggml-tiny.en-q5_1.bin"
Remove-Item "$env:TEMP\ggml-tiny.en-q5_1.bin"

scribe doctor
scribe transcribe path\to\sample.wav
~~~

## Architecture Overview

~~~mermaid
flowchart LR
  CLI["scribe CLI (M1)"] --> SC["SessionController"]
  WAV["Local PCM WAV Loader"] --> SC
  SC --> ENG["SpeechEngine (pywhispercpp CPU)"]
  ENG --> TXT["TextProcessor (verbatim)"]
  TXT --> SINK["DeliverySink (stdout in M1)"]
  CFG["YAML Config & Model Manifest"] --> SC
~~~

See `docs/ARCHITECTURE.md`, `docs/CONFIGURATION.md`, `docs/PRIVACY.md`, `docs/TESTING.md`, and `docs/ROADMAP.md`.

## License

Original Scribe code is MIT-licensed (`LICENSE`). Third-party dependencies, model weights, and OS prerequisites are tracked in `THIRD_PARTY_NOTICES.md`.
