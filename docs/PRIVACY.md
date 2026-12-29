# Privacy Guarantees

1. Zero network requests during normal startup, diagnostics, capture, and transcription.
2. No implicit model downloads; missing models fail with explicit setup steps.
3. `privacy.persist_audio` and `privacy.persist_transcripts` default to `false` and reject `true` until explicit retention is implemented.
4. Dictated text is data: never executed and never followed by a synthesized Enter.
