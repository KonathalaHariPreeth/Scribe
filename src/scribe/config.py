"""Typed YAML configuration loading and strict schema validation."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from scribe.models import load_manifest
from scribe.paths import ScribePaths, get_paths

SUPPORTED_SCHEMA_VERSION = 1
VALID_MODES = frozenset({"type", "agent", "both"})
VALID_CAPTURE_POLICIES = frozenset({"on_trigger", "continuous_preroll"})
VALID_RESIDENCIES = frozenset({"warm_cpu", "warm_gpu", "idle_unload"})
VALID_TEXT_PROFILES = frozenset({"verbatim"})
VALID_FOCUS_POLICIES = frozenset({"abort"})
VALID_CLIPBOARD_POLICIES = frozenset({"text_only_strict"})
VALID_TERMINAL_MULTILINE_POLICIES = frozenset({"reject"})
VALID_PASTE_CHORDS = frozenset({"Ctrl+V", "Ctrl+Shift+V", "Shift+Insert", "Cmd+V"})
VALID_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
VALID_IPC_CAPABILITIES = frozenset({"status", "meter", "captions", "agent_delivery", "control"})
VALID_IDLE_STYLES = frozenset({"hidden", "compact_pill"})
FORBIDDEN_DEFAULT_HOTKEYS = frozenset({"ctrl+c", "ctrl+r", "alt+space", "right alt"})


class ConfigValidationError(ValueError):
    """Raised when configuration YAML violates Scribe's schema or safety rules."""


@dataclass(frozen=True)
class HotkeysConfig:
    toggle: str | None
    hold: str | None


@dataclass(frozen=True)
class AudioConfig:
    device: str
    capture_policy: str
    preroll_ms: int
    endpoint_silence_ms: int
    max_utterance_s: int


@dataclass(frozen=True)
class EngineConfig:
    profile: str
    residency: str
    idle_timeout_s: int
    cpu_threads: int
    optional_cpu_fallback: bool


@dataclass(frozen=True)
class TextConfig:
    profile: str
    dictionary_path: str | None


@dataclass(frozen=True)
class DeliveryConfig:
    focus_change_policy: str
    clipboard_policy: str
    terminal_multiline_policy: str
    host_profiles: dict[str, str]


@dataclass(frozen=True)
class IpcConfig:
    bind_host: str
    loopback_port: int
    credential_ref: str
    enabled_capabilities: tuple[str, ...]


@dataclass(frozen=True)
class PrivacyConfig:
    persist_audio: bool
    persist_transcripts: bool


@dataclass(frozen=True)
class UiConfig:
    idle_style: str
    meter_hz: int
    reduced_motion: bool


@dataclass(frozen=True)
class ScribeConfig:
    schema_version: int
    mode: str
    hotkeys: HotkeysConfig
    audio: AudioConfig
    engine: EngineConfig
    text: TextConfig
    delivery: DeliveryConfig
    ipc: IpcConfig
    privacy: PrivacyConfig
    ui: UiConfig


def load_default_config_dict() -> dict[str, Any]:
    """Load packaged default configuration YAML."""
    raw_text = (
        resources.files("scribe.resources")
        .joinpath("default_config.yaml")
        .read_text(encoding="utf-8")
    )
    loaded = yaml.safe_load(raw_text)
    if not isinstance(loaded, dict):
        raise ConfigValidationError("Packaged default_config.yaml must be a YAML mapping.")
    return {str(k): v for k, v in loaded.items()}


def _deep_merge_strict(
    defaults: dict[str, Any],
    overrides: dict[str, Any],
    *,
    prefix: str = "",
    allow_arbitrary_keys_at: frozenset[str] = frozenset({"delivery.host_profiles"}),
) -> dict[str, Any]:
    """Merge user overrides into defaults while strictly rejecting unknown keys."""
    merged: dict[str, Any] = dict(defaults)
    for key, value in overrides.items():
        if not isinstance(key, str):
            loc = prefix or "<root>"
            raise ConfigValidationError(f"Configuration key at '{loc}' must be a string.")
        dotted = f"{prefix}.{key}" if prefix else key
        if prefix in allow_arbitrary_keys_at:
            merged[key] = value
            continue
        if key not in defaults:
            raise ConfigValidationError(f"Unknown configuration key: '{dotted}'.")
        default_val = defaults[key]
        if isinstance(default_val, dict):
            if not isinstance(value, dict):
                raise ConfigValidationError(f"Configuration section '{dotted}' must be a mapping.")
            if dotted in allow_arbitrary_keys_at:
                merged[key] = dict(value)
            else:
                merged[key] = _deep_merge_strict(
                    default_val,
                    value,
                    prefix=dotted,
                    allow_arbitrary_keys_at=allow_arbitrary_keys_at,
                )
        else:
            merged[key] = value
    return merged


def _require_bool(val: Any, field: str) -> bool:
    if not isinstance(val, bool):
        raise ConfigValidationError(f"'{field}' must be a boolean.")
    return val


def _require_int(val: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ConfigValidationError(f"'{field}' must be an integer.")
    if val < minimum or val > maximum:
        raise ConfigValidationError(
            f"'{field}' must be between {minimum} and {maximum} (got {val})."
        )
    return val


def _require_enum(val: Any, field: str, allowed: frozenset[str]) -> str:
    if not isinstance(val, str) or val not in allowed:
        opts = ", ".join(sorted(allowed))
        raise ConfigValidationError(f"'{field}' must be one of [{opts}] (got {val!r}).")
    return val


def _require_optional_str(val: Any, field: str) -> str | None:
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ConfigValidationError(f"'{field}' must be a non-empty string or null.")
    return val.strip()


def validate_config_dict(
    raw: dict[str, Any],
    *,
    known_profiles: frozenset[str] | None = None,
) -> ScribeConfig:
    """Validate a raw dictionary (merged onto packaged defaults) into a ScribeConfig."""
    if not isinstance(raw, dict):
        raise ConfigValidationError("Configuration root must be a YAML mapping.")

    defaults = load_default_config_dict()
    merged = _deep_merge_strict(defaults, raw)

    schema_version = _require_int(merged["schema_version"], "schema_version", minimum=1, maximum=1)
    mode = _require_enum(merged["mode"], "mode", VALID_MODES)

    hk_raw = merged["hotkeys"]
    toggle = _require_optional_str(hk_raw["toggle"], "hotkeys.toggle")
    hold = _require_optional_str(hk_raw["hold"], "hotkeys.hold")
    if toggle is not None and hold is not None and toggle.lower() == hold.lower():
        raise ConfigValidationError(
            f"Conflicting hotkeys: hotkeys.toggle and hotkeys.hold cannot both be '{toggle}'."
        )
    for field_name, hk in (("hotkeys.toggle", toggle), ("hotkeys.hold", hold)):
        if hk is not None and hk.lower() in FORBIDDEN_DEFAULT_HOTKEYS:
            raise ConfigValidationError(
                f"Unsafe hotkey '{hk}' for {field_name}: conflicts with standard OS shortcuts."
            )
    hotkeys = HotkeysConfig(toggle=toggle, hold=hold)

    au_raw = merged["audio"]
    device_raw = au_raw["device"]
    if not isinstance(device_raw, str) or not device_raw.strip():
        raise ConfigValidationError("'audio.device' must be a non-empty string.")
    capture_policy = _require_enum(
        au_raw["capture_policy"], "audio.capture_policy", VALID_CAPTURE_POLICIES
    )
    preroll_ms = _require_int(au_raw["preroll_ms"], "audio.preroll_ms", minimum=0, maximum=300)
    if capture_policy == "on_trigger" and preroll_ms != 0:
        raise ConfigValidationError(
            "'audio.preroll_ms' must be 0 when audio.capture_policy is 'on_trigger'."
        )
    endpoint_silence_ms = _require_int(
        au_raw["endpoint_silence_ms"], "audio.endpoint_silence_ms", minimum=100, maximum=5000
    )
    max_utterance_s = _require_int(
        au_raw["max_utterance_s"], "audio.max_utterance_s", minimum=1, maximum=300
    )
    audio = AudioConfig(
        device=device_raw.strip(),
        capture_policy=capture_policy,
        preroll_ms=preroll_ms,
        endpoint_silence_ms=endpoint_silence_ms,
        max_utterance_s=max_utterance_s,
    )

    eng_raw = merged["engine"]
    profile_raw = eng_raw["profile"]
    if not isinstance(profile_raw, str) or not profile_raw.strip():
        raise ConfigValidationError("'engine.profile' must be a non-empty string.")
    valid_profiles = (
        known_profiles if known_profiles is not None else frozenset(load_manifest().keys())
    )
    if profile_raw not in valid_profiles:
        opts = ", ".join(sorted(valid_profiles))
        raise ConfigValidationError(
            f"Unknown 'engine.profile': '{profile_raw}'. Known profiles: [{opts}]."
        )
    engine = EngineConfig(
        profile=profile_raw,
        residency=_require_enum(eng_raw["residency"], "engine.residency", VALID_RESIDENCIES),
        idle_timeout_s=_require_int(
            eng_raw["idle_timeout_s"], "engine.idle_timeout_s", minimum=10, maximum=86400
        ),
        cpu_threads=_require_int(
            eng_raw["cpu_threads"], "engine.cpu_threads", minimum=1, maximum=64
        ),
        optional_cpu_fallback=_require_bool(
            eng_raw["optional_cpu_fallback"], "engine.optional_cpu_fallback"
        ),
    )

    txt_raw = merged["text"]
    text = TextConfig(
        profile=_require_enum(txt_raw["profile"], "text.profile", VALID_TEXT_PROFILES),
        dictionary_path=_require_optional_str(txt_raw["dictionary_path"], "text.dictionary_path"),
    )

    del_raw = merged["delivery"]
    raw_hosts = del_raw["host_profiles"]
    if not isinstance(raw_hosts, dict):
        raise ConfigValidationError("'delivery.host_profiles' must be a mapping.")
    host_profiles: dict[str, str] = {}
    for host_name, chord in raw_hosts.items():
        if not isinstance(host_name, str) or not host_name.strip():
            raise ConfigValidationError(
                "Host profile key in 'delivery.host_profiles' must be a non-empty string."
            )
        host_profiles[host_name.strip()] = _require_enum(
            chord, f"delivery.host_profiles.{host_name}", VALID_PASTE_CHORDS
        )
    delivery = DeliveryConfig(
        focus_change_policy=_require_enum(
            del_raw["focus_change_policy"],
            "delivery.focus_change_policy",
            VALID_FOCUS_POLICIES,
        ),
        clipboard_policy=_require_enum(
            del_raw["clipboard_policy"],
            "delivery.clipboard_policy",
            VALID_CLIPBOARD_POLICIES,
        ),
        terminal_multiline_policy=_require_enum(
            del_raw["terminal_multiline_policy"],
            "delivery.terminal_multiline_policy",
            VALID_TERMINAL_MULTILINE_POLICIES,
        ),
        host_profiles=host_profiles,
    )

    ipc_raw = merged["ipc"]
    bind_host = _require_enum(ipc_raw["bind_host"], "ipc.bind_host", VALID_LOOPBACK_HOSTS)
    loopback_port = _require_int(
        ipc_raw["loopback_port"], "ipc.loopback_port", minimum=1024, maximum=65535
    )
    cred_ref = ipc_raw["credential_ref"]
    if not isinstance(cred_ref, str) or not cred_ref.strip():
        raise ConfigValidationError("'ipc.credential_ref' must be a non-empty identifier.")
    if any(ch.isspace() for ch in cred_ref) or len(cred_ref) > 64:
        raise ConfigValidationError(
            "'ipc.credential_ref' must be a short reference name without spaces "
            "(do not store secrets in YAML)."
        )
    raw_caps = ipc_raw["enabled_capabilities"]
    if not isinstance(raw_caps, list):
        raise ConfigValidationError("'ipc.enabled_capabilities' must be a list.")
    caps: list[str] = []
    for item in raw_caps:
        cap = _require_enum(item, "ipc.enabled_capabilities[]", VALID_IPC_CAPABILITIES)
        if cap not in caps:
            caps.append(cap)
    ipc = IpcConfig(
        bind_host=bind_host,
        loopback_port=loopback_port,
        credential_ref=cred_ref,
        enabled_capabilities=tuple(caps),
    )

    priv_raw = merged["privacy"]
    persist_audio = _require_bool(priv_raw["persist_audio"], "privacy.persist_audio")
    persist_transcripts = _require_bool(
        priv_raw["persist_transcripts"], "privacy.persist_transcripts"
    )
    if persist_audio:
        raise ConfigValidationError(
            "'privacy.persist_audio: true' is rejected: audio persistence is not implemented."
        )
    if persist_transcripts:
        raise ConfigValidationError(
            "'privacy.persist_transcripts: true' is rejected: "
            "transcript persistence is not implemented."
        )
    privacy = PrivacyConfig(
        persist_audio=persist_audio,
        persist_transcripts=persist_transcripts,
    )

    ui_raw = merged["ui"]
    ui = UiConfig(
        idle_style=_require_enum(ui_raw["idle_style"], "ui.idle_style", VALID_IDLE_STYLES),
        meter_hz=_require_int(ui_raw["meter_hz"], "ui.meter_hz", minimum=1, maximum=60),
        reduced_motion=_require_bool(ui_raw["reduced_motion"], "ui.reduced_motion"),
    )

    return ScribeConfig(
        schema_version=schema_version,
        mode=mode,
        hotkeys=hotkeys,
        audio=audio,
        engine=engine,
        text=text,
        delivery=delivery,
        ipc=ipc,
        privacy=privacy,
        ui=ui,
    )


def load_config(
    config_path: Path | None = None,
    paths: ScribePaths | None = None,
) -> tuple[ScribeConfig, Path | None]:
    """Load and validate user YAML config (or packaged defaults if no user file exists)."""
    resolved_paths = paths or get_paths()
    explicit = config_path is not None
    target = config_path if config_path is not None else resolved_paths.config_file

    if not target.exists():
        if explicit:
            raise FileNotFoundError(f"Configuration file not found: {target}")
        return validate_config_dict({}), None

    try:
        raw_text = target.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigValidationError(f"Invalid YAML syntax in {target}: {exc}") from exc

    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise ConfigValidationError(f"Configuration file {target} must contain a YAML mapping.")

    return validate_config_dict(parsed), target
