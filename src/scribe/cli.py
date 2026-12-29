"""Command-line interface for Scribe (Milestones 1 & 2 - argparse)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from scribe import __version__
from scribe.audio.mic_capture import (
    AudioCaptureError,
    LiveMicRecorder,
    list_input_devices,
)
from scribe.audio.wav_loader import AudioLoadError, load_wav_mono_16k
from scribe.config import ConfigValidationError, load_config
from scribe.daemon import DictationDaemon
from scribe.delivery.agent import AgentDeliverySink
from scribe.delivery.base import DeliverySink, StdoutDeliverySink
from scribe.doctor import run_doctor
from scribe.engines.base import EngineError
from scribe.engines.whispercpp import WhisperCppEngine
from scribe.ipc.server import LoopbackIpcServer
from scribe.models import (
    ModelError,
    get_profile,
    import_model,
    list_models,
    remove_model,
    resolve_installed_model,
)
from scribe.platform.hotkey_parser import HotkeyError, HotkeySpec, parse_hotkey
from scribe.platform.win32_delivery import WindowsCursorDeliverySink
from scribe.platform.win32_hotkeys import HotkeyHookError, Win32HotkeyListener
from scribe.sessions.controller import SessionController
from scribe.sessions.types import RoutingMode, SessionState


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scribe",
        description="Scribe - Your voice, written locally. Offline CPU-first dictation CLI.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"scribe {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    doctor_p = subparsers.add_parser(
        "doctor",
        help="Check runtime, configuration, optional backend, and local model status.",
    )
    doctor_p.add_argument("--config", type=Path, default=None, help="Path to YAML config file.")
    doctor_p.add_argument(
        "--json", dest="as_json", action="store_true", help="Emit machine-readable JSON."
    )
    doctor_p.add_argument(
        "--skip-checksum",
        action="store_true",
        help="Skip SHA-256 verification of the installed model file.",
    )

    config_p = subparsers.add_parser("config", help="Validate configuration files.")
    config_sub = config_p.add_subparsers(dest="config_command", metavar="<subcommand>")
    validate_p = config_sub.add_parser("validate", help="Validate a YAML config against schema v1.")
    validate_p.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to YAML config file (defaults to user config).",
    )

    models_p = subparsers.add_parser("models", help="Inspect, import, or remove local models.")
    models_sub = models_p.add_subparsers(dest="models_command", metavar="<subcommand>")

    models_list_p = models_sub.add_parser(
        "list", help="List verified model profiles, install status, and disk usage."
    )
    models_list_p.add_argument(
        "--json", dest="as_json", action="store_true", help="Emit machine-readable JSON."
    )

    models_import_p = models_sub.add_parser(
        "import", help="Verify and import a local model file into Scribe's model store."
    )
    models_import_p.add_argument("profile", help="Manifest profile ID (e.g. whisper-tiny-en-q5_1).")
    models_import_p.add_argument("file", type=Path, help="Path to local downloaded model file.")

    models_remove_p = models_sub.add_parser(
        "remove", help="Remove an installed local model file to reclaim disk space."
    )
    models_remove_p.add_argument("profile", help="Manifest profile ID to remove.")

    audio_p = subparsers.add_parser("audio", help="Inspect local microphone input devices.")
    audio_sub = audio_p.add_subparsers(dest="audio_command", metavar="<subcommand>")
    audio_dev_p = audio_sub.add_parser("devices", help="List available audio input devices.")
    audio_dev_p.add_argument(
        "--json", dest="as_json", action="store_true", help="Emit machine-readable JSON."
    )

    transcribe_p = subparsers.add_parser(
        "transcribe",
        help="Transcribe a local uncompressed PCM .wav file offline on CPU.",
    )
    transcribe_p.add_argument("audio_file", type=Path, help="Path to local PCM .wav file.")
    transcribe_p.add_argument(
        "--config", type=Path, default=None, help="Optional YAML config file."
    )
    transcribe_p.add_argument(
        "--model",
        dest="model_profile",
        default=None,
        help="Override configured model profile ID.",
    )
    transcribe_p.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Override CPU thread count (1..64).",
    )
    transcribe_p.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit JSON with transcript and timing metrics.",
    )

    run_p = subparsers.add_parser(
        "run",
        help="Run the warm-RAM headless Windows dictation daemon.",
    )
    run_p.add_argument("--config", type=Path, default=None, help="Optional YAML config file.")
    run_p.add_argument(
        "--device",
        default=None,
        help="Override input audio device ('default', index, or name substring).",
    )
    run_p.add_argument(
        "--model",
        dest="model_profile",
        default=None,
        help="Override configured model profile ID.",
    )
    run_p.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Override CPU thread count (1..64).",
    )
    run_p.add_argument(
        "--toggle",
        dest="toggle_hotkey",
        default=None,
        help="Override toggle hotkey (e.g. 'Ctrl+Shift+Space' or 'none').",
    )
    run_p.add_argument(
        "--hold",
        dest="hold_hotkey",
        default=None,
        help="Override push-to-talk hold hotkey (e.g. 'Ctrl+Alt+Space' or 'none').",
    )
    run_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print transcripts to stdout instead of pasting into the active cursor.",
    )
    run_p.add_argument(
        "--mode",
        choices=["type", "agent", "both"],
        default=None,
        help="Override delivery routing mode (type, agent, or both).",
    )
    run_p.add_argument(
        "--ipc-port",
        type=int,
        default=None,
        help="Override loopback WebSocket IPC port (default from config).",
    )
    run_p.add_argument(
        "--no-warmup",
        action="store_true",
        help="Defer model loading until the first dictation utterance.",
    )

    return parser


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(
        config_path=args.config,
        verify_model_checksum=not args.skip_checksum,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Scribe {report.version} - Diagnostics ({report.overall_state})")
        print(f"OS: {report.environment['os']} ({report.environment['machine']})")
        print(f"Config path: {report.environment['config_file']}")
        print(f"Models dir:  {report.environment['models_dir']}")
        print()
        for chk in report.checks:
            tag = chk.status.value.upper()
            print(f"[{tag}] {chk.name}: {chk.summary}")
            if chk.remediation:
                for line in chk.remediation.splitlines():
                    print(f"       -> {line}")
    return 0 if report.ready_for_transcription else 1


def _cmd_config_validate(args: argparse.Namespace) -> int:
    try:
        cfg, loaded_path = load_config(config_path=args.config)
    except (FileNotFoundError, ConfigValidationError) as exc:
        print(f"Config invalid: {exc}", file=sys.stderr)
        return 1

    origin = str(loaded_path) if loaded_path else "packaged defaults"
    print(
        f"Config valid (schema v{cfg.schema_version}, source={origin}, "
        f"mode={cfg.mode}, profile={cfg.engine.profile}, cpu_threads={cfg.engine.cpu_threads})."
    )
    return 0


def _cmd_models_list(args: argparse.Namespace) -> int:
    statuses = list_models()
    total_bytes = sum(s.size_on_disk_bytes for s in statuses)

    if args.as_json:
        payload = {
            "total_installed_bytes": total_bytes,
            "models": [
                {
                    "id": s.profile.id,
                    "filename": s.profile.filename,
                    "installed": s.installed,
                    "expected_bytes": s.profile.size_bytes,
                    "size_on_disk_bytes": s.size_on_disk_bytes,
                    "english_only": s.profile.english_only,
                    "recommended_default": s.profile.recommended_default,
                    "runtime": s.profile.runtime,
                    "path": str(s.path),
                }
                for s in statuses
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    for s in statuses:
        state = "INSTALLED" if s.installed else "not installed"
        lang_tag = "English-only" if s.profile.english_only else "Multilingual"
        default_tag = " [default]" if s.profile.recommended_default else ""
        expected_mib = s.profile.size_bytes / (1024 * 1024)
        print(f"- {s.profile.id}{default_tag} ({lang_tag}, {expected_mib:.1f} MiB) - {state}")
        if s.installed:
            print(f"    path: {s.path}")
    print(f"\nTotal local model disk use: {total_bytes / (1024 * 1024):.1f} MiB")
    return 0


def _cmd_models_import(args: argparse.Namespace) -> int:
    try:
        status = import_model(args.profile, args.file)
    except (FileNotFoundError, ModelError) as exc:
        print(f"Model import failed: {exc}", file=sys.stderr)
        return 1

    mib = status.size_on_disk_bytes / (1024 * 1024)
    print(f"Imported '{status.profile.id}' ({mib:.1f} MiB, SHA-256 verified) to {status.path}")
    return 0


def _cmd_models_remove(args: argparse.Namespace) -> int:
    try:
        removed = remove_model(args.profile)
    except ModelError as exc:
        print(f"Model removal failed: {exc}", file=sys.stderr)
        return 1

    if removed:
        print(f"Removed local model '{args.profile}'.")
    else:
        print(f"Model '{args.profile}' was not installed.")
    return 0


def _cmd_audio_devices(args: argparse.Namespace) -> int:
    try:
        devices = list_input_devices()
    except AudioCaptureError as exc:
        print(f"Audio device error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        payload = [
            {
                "index": d.index,
                "name": d.name,
                "hostapi": d.hostapi,
                "max_input_channels": d.max_input_channels,
                "default_samplerate": d.default_samplerate,
                "is_default": d.is_default,
            }
            for d in devices
        ]
        print(json.dumps(payload, indent=2))
        return 0

    if not devices:
        print("No audio input devices found.")
        return 1

    for dev in devices:
        marker = " [default]" if dev.is_default else ""
        print(
            f"[{dev.index:>2}] {dev.name}{marker} "
            f"({dev.hostapi}, {dev.max_input_channels} ch, {int(dev.default_samplerate)} Hz)"
        )
    return 0


def _cmd_transcribe(args: argparse.Namespace) -> int:
    try:
        cfg, _ = load_config(config_path=args.config)
    except (FileNotFoundError, ConfigValidationError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    profile_id = args.model_profile or cfg.engine.profile
    threads = args.threads if args.threads is not None else cfg.engine.cpu_threads
    if threads < 1 or threads > 64:
        print("Error: --threads must be between 1 and 64.", file=sys.stderr)
        return 1

    try:
        profile = get_profile(profile_id)
        model_path = resolve_installed_model(profile_id)
        audio = load_wav_mono_16k(args.audio_file)
    except (FileNotFoundError, ModelError, AudioLoadError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    engine = WhisperCppEngine(
        profile=profile,
        model_path=model_path,
        cpu_threads=threads,
    )
    sinks: tuple[DeliverySink, ...] = () if args.as_json else (StdoutDeliverySink(),)
    controller = SessionController(
        engine=engine,
        sinks=sinks,
        mode=RoutingMode(cfg.mode),
    )

    try:
        result = controller.transcribe_audio(audio)
    except EngineError as exc:
        print(f"Transcription error: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.close()

    if result.state is SessionState.FAILED:
        print(f"Transcription failed: {result.error}", file=sys.stderr)
        return 1

    if args.as_json:
        tr = result.transcription
        payload = {
            "session_id": result.session_id,
            "state": result.state.value,
            "model_profile": profile.id,
            "text": result.text,
            "audio_duration_s": round(tr.audio_duration_s, 3) if tr else 0.0,
            "load_ms": round(tr.load_ms, 2) if (tr and tr.load_ms is not None) else None,
            "transcribe_ms": round(tr.transcribe_ms, 2) if tr else 0.0,
        }
        print(json.dumps(payload, indent=2))
    elif not result.text:
        print("(no speech detected)", file=sys.stderr)

    return 0


def _resolve_hotkey_override(cli_val: str | None, config_val: str | None) -> HotkeySpec | None:
    raw = config_val if cli_val is None else (None if cli_val.lower() == "none" else cli_val)
    return parse_hotkey(raw) if raw is not None else None


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        cfg, _ = load_config(config_path=args.config)
    except (FileNotFoundError, ConfigValidationError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    profile_id = args.model_profile or cfg.engine.profile
    threads = args.threads if args.threads is not None else cfg.engine.cpu_threads
    if threads < 1 or threads > 64:
        print("Error: --threads must be between 1 and 64.", file=sys.stderr)
        return 1

    try:
        toggle_spec = _resolve_hotkey_override(args.toggle_hotkey, cfg.hotkeys.toggle)
        hold_spec = _resolve_hotkey_override(args.hold_hotkey, cfg.hotkeys.hold)
        if toggle_spec is None and hold_spec is None:
            raise HotkeyError("At least one of --toggle or --hold must be enabled.")
        profile = get_profile(profile_id)
        model_path = resolve_installed_model(profile_id)
    except (FileNotFoundError, ModelError, HotkeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    routing_mode = RoutingMode(args.mode or cfg.mode)
    ipc_port = args.ipc_port if args.ipc_port is not None else cfg.ipc.loopback_port
    device_spec = args.device if args.device is not None else cfg.audio.device
    engine = WhisperCppEngine(profile=profile, model_path=model_path, cpu_threads=threads)

    ipc_server: LoopbackIpcServer | None = None
    sinks: list[DeliverySink] = []
    if routing_mode in (RoutingMode.TYPE, RoutingMode.BOTH):
        sinks.append(
            StdoutDeliverySink() if args.dry_run else WindowsCursorDeliverySink(config=cfg.delivery)
        )
    if routing_mode in (RoutingMode.AGENT, RoutingMode.BOTH):
        ipc_server = LoopbackIpcServer(
            host=cfg.ipc.bind_host,
            port=ipc_port,
            enabled_capabilities=cfg.ipc.enabled_capabilities,
        )
        sinks.append(AgentDeliverySink(bridge=ipc_server))

    daemon_ref: list[DictationDaemon] = []

    def _on_action(action: object) -> None:
        from scribe.platform.hotkey_parser import HotkeyAction

        if daemon_ref and isinstance(action, HotkeyAction):
            daemon_ref[0].handle_hotkey_action(action)

    def _on_max_duration() -> None:
        if daemon_ref:
            daemon_ref[0].handle_max_duration()

    recorder = LiveMicRecorder(
        device=device_spec,
        max_utterance_s=cfg.audio.max_utterance_s,
        on_max_duration=_on_max_duration,
    )
    listener = Win32HotkeyListener(
        toggle=toggle_spec,
        hold=hold_spec,
        on_action=_on_action,
    )
    daemon = DictationDaemon(
        engine=engine,
        recorder=recorder,
        hotkey_listener=listener,
        sinks=tuple(sinks),
        mode=routing_mode,
        warm_up_on_start=not args.no_warmup,
    )
    daemon_ref.append(daemon)

    toggle_label = toggle_spec.raw if toggle_spec else "disabled"
    hold_label = hold_spec.raw if hold_spec else "disabled"
    sink_label = ", ".join(s.destination for s in sinks)
    print(
        f"Scribe {__version__} headless daemon | model={profile.id} | "
        f"mode={routing_mode.value} | device={device_spec} | sinks={sink_label}",
        file=sys.stderr,
    )
    print(f"Hotkeys: toggle={toggle_label} | hold={hold_label} | cancel=Esc", file=sys.stderr)

    try:
        if ipc_server is not None:
            ipc_server.start()
            print(
                f"Loopback IPC listening on ws://{cfg.ipc.bind_host}:{ipc_server.bound_port} "
                f"(session token: {ipc_server.auth_token})",
                file=sys.stderr,
            )
        return daemon.run_forever()
    except (EngineError, AudioCaptureError, HotkeyHookError, OSError) as exc:
        print(f"Daemon error: {exc}", file=sys.stderr)
        return 1
    finally:
        if ipc_server is not None:
            ipc_server.stop()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "config":
        if args.config_command == "validate":
            return _cmd_config_validate(args)
        parser.parse_args(["config", "--help"])
        return 2
    if args.command == "models":
        if args.models_command == "list":
            return _cmd_models_list(args)
        if args.models_command == "import":
            return _cmd_models_import(args)
        if args.models_command == "remove":
            return _cmd_models_remove(args)
        parser.parse_args(["models", "--help"])
        return 2
    if args.command == "audio":
        if args.audio_command == "devices":
            return _cmd_audio_devices(args)
        parser.parse_args(["audio", "--help"])
        return 2
    if args.command == "transcribe":
        return _cmd_transcribe(args)
    if args.command == "run":
        return _cmd_run(args)

    parser.print_help()
    return 0
