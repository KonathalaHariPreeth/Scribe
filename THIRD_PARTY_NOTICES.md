# Third-Party Notices

Original Scribe source code is licensed under the MIT License (see `LICENSE`).
Scribe does not redistribute model weights or GPU runtimes by default.

## 1. Core Application Dependencies
- `PyYAML` (`>=6.0.2`, MIT) - https://pypi.org/project/PyYAML/ (not redistributed)
- `platformdirs` (`>=4.2.0`, MIT) - https://pypi.org/project/platformdirs/ (not redistributed)

## 2. Optional CPU Inference Dependencies (`scribe[whispercpp]`)
- `pywhispercpp` (`>=1.5.0`, MIT; bundles `whisper.cpp`, MIT) - https://github.com/absadiki/pywhispercpp
- `NumPy` (`>=1.26.0`, BSD-3-Clause) - https://numpy.org/

## 3. Model Weights & GGML Conversions (Explicit User Acquisition)
- `whisper-tiny-en-q5_1` (`ggml-tiny.en-q5_1.bin`) - Weights: MIT (`openai/whisper`), Conversion: MIT (`ggml-org/whisper.cpp`), Source: https://huggingface.co/ggerganov/whisper.cpp
- `whisper-base-en-q5_1` (`ggml-base.en-q5_1.bin`) - Weights: MIT, Conversion: MIT, Source: https://huggingface.co/ggerganov/whisper.cpp
- `whisper-tiny-q5_1` (`ggml-tiny-q5_1.bin`) - Weights: MIT, Conversion: MIT, Source: https://huggingface.co/ggerganov/whisper.cpp
- `whisper-base-q5_1` (`ggml-base-q5_1.bin`) - Weights: MIT, Conversion: MIT, Source: https://huggingface.co/ggerganov/whisper.cpp

## 4. Development & Test Dependencies (`scribe[dev]`)
- `pytest` (MIT), `ruff` (MIT), `mypy` (MIT), `types-PyYAML` (Apache-2.0), `build` (MIT).

## 5. Platform Prerequisites (Not MIT-Licensed Scribe Code)
- **Windows 11:** Windows OS, Win32 APIs, VC++ Redistributable (if required by wheels), audio drivers, and (M4+) Edge WebView2.
- **macOS (M5+):** macOS, Core Audio, AppKit/NSPanel, WKWebView.
- **Optional GPU acceleration (deferred):** Not required for Scribe Lite.

## 6. Deferred / Unverified Candidates (Not Shipped)
- Parakeet TDT 0.6B variants, `faster-whisper` / CTranslate2, Moonshine streaming preview, Silero VAD (M3).
