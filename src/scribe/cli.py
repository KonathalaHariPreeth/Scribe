"""Command-line interface for Scribe (Milestone 1 - argparse)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from scribe import __version__
from scribe.audio.wav_loader import AudioLoadError, load_wav_mono_16k
from scribe.config import ConfigValidationError, load_config
from scribe.delivery.base import DeliverySink, StdoutDeliverySink
from scribe.doctor import run_doctor
from scribe.engines.base import EngineError
from scribe.engines.whispercpp import WhisperCppEngine
from scribe.models import (
    ModelError,
    get_profile,
    import_model,
    list_models,
    remove_model,
    resolve_installed_model,
)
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
    if args.command == "transcribe":
        return _cmd_transcribe(args)

    parser.print_help()
    return 0
