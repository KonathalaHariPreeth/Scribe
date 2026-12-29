# Configuration Reference

Validate configuration with `scribe config validate [--config path\to\config.yaml]`.
Environment overrides: `SCRIBE_CONFIG_DIR`, `SCRIBE_DATA_DIR`, `SCRIBE_CACHE_DIR`.
Unknown keys, non-loopback `ipc.bind_host`, conflicting/unsafe hotkeys, unknown `engine.profile`, and `privacy.persist_* = true` are rejected.
