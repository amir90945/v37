"""Stable application entry point for Railway, Docker, systemd, and local runs."""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path


def _startup_hint(exc: BaseException) -> str:
    """Return a safe, actionable startup hint without exposing secrets."""
    message = str(exc).strip() or exc.__class__.__name__
    lowered = message.lower()
    if "bot_token" in lowered or "invalid token" in lowered:
        return (
            "BOT_TOKEN is missing or invalid. Add the exact token from @BotFather "
            "to Railway Variables (without quotes or spaces)."
        )
    if "bot_username" in lowered or "telegram username" in lowered:
        return (
            "BOT_USERNAME is optional. Use only the username, such as MyBot_bot, or remove this Railway "
            "variable and the bot will detect its authenticated username automatically."
        )
    if "admin_ids" in lowered or "admin_id" in lowered:
        return "Set ADMIN_IDS to one or more numeric Telegram user IDs, for example: 123456789"
    if "channel_id" in lowered or "chat not found" in lowered:
        return (
            "Set PUBLIC_CHANNEL_ID and PRIVATE_CHANNEL_ID to numeric channel IDs starting with -100, "
            "and add the bot as an administrator in both channels."
        )
    if "permission denied" in lowered:
        return "The runtime cannot write to data/logs. Use the included Docker entrypoint or a writable Railway Volume."
    if "timezone" in lowered or "zoneinfo" in lowered:
        return "BOT_TIMEZONE must be an IANA timezone such as Asia/Tehran. The Docker image includes tzdata."
    if "another vordexfx bot process" in lowered:
        return "Only one local bot process may use the same database. On Railway leave ENABLE_PROCESS_LOCK unset."
    if "conflict" in lowered and "getupdates" in lowered:
        return "Another deployment is still polling. Keep one Railway replica; this version retries until the old deployment stops."
    if "networkerror" in lowered or "connecterror" in lowered or "name resolution" in lowered:
        return "Telegram is temporarily unreachable. This version retries automatically; verify Railway outbound networking if it persists."
    return "Review the first STARTUP ERROR line in the logs and verify Railway Variables."


def _validate_packaged_runtime() -> None:
    """Verify that the extracted all-in-one release is complete."""
    project_root = Path(__file__).resolve().parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    try:
        from restore_runtime import ensure_runtime

        ensure_runtime(project_root)
    except Exception as exc:
        # Raise a precise error before bot.py imports core/modules.
        raise RuntimeError(f"Unable to validate unified package: {exc}") from exc


def run_bot() -> None:
    """Import and start the bot lazily so startup failures are diagnosable."""
    _validate_packaged_runtime()
    from bot import main as bot_main

    bot_main()


def run_build_check() -> None:
    """Run an offline, side-effect-isolated application build check.

    This mode is safe for Docker/Railway build stages: it uses a temporary
    database and placeholder Telegram values, performs no network requests,
    builds every handler, and renders representative BUY/SELL signal images.
    """
    project_root = Path(__file__).resolve().parent
    previous: dict[str, str | None] = {}
    with tempfile.TemporaryDirectory(prefix="vordex-build-check-") as temp_dir:
        temp = Path(temp_dir)
        placeholder_bot_token = f"{123456789}:{chr(65) * 32}"
        overrides = {
            "BOT_TOKEN": placeholder_bot_token,
            "ADMIN_IDS": "123456789",
            "PUBLIC_CHANNEL_ID": "-1001111111111",
            "PRIVATE_CHANNEL_ID": "-1002222222222",
            "DB_FILE": str(temp / "vordex.sqlite3"),
            "DATABASE_URL": "",
            "LOG_DIR": str(temp / "logs"),
            "BACKUP_DIR": str(temp / "backups"),
            "HEARTBEAT_FILE": str(temp / "heartbeat.json"),
            "PERSISTENCE_FILE": str(temp / "telegram-state.pickle"),
            "METRICS_FILE": str(temp / "metrics.json"),
            "WEBAPP_URL": "",
            "ENABLE_PROCESS_LOCK": "false",
        }
        for key, value in overrides.items():
            previous[key] = os.environ.get(key)
            os.environ[key] = value
        try:
            _validate_packaged_runtime()
            from bot import build_application
            from config import SETTINGS
            from core.db import load_db
            from modules.signal_image import create_signal_image

            SETTINGS.validate()
            database = load_db()
            if not isinstance(database, dict) or "users" not in database:
                raise RuntimeError("database bootstrap returned an invalid payload")
            application = build_application()
            handler_count = sum(len(group) for group in application.handlers.values())
            if handler_count < 1:
                raise RuntimeError("application built without Telegram handlers")

            generated: list[Path] = []
            try:
                generated.append(
                    Path(create_signal_image("XAUUSD", "2335.50", ["2340", "2347.50", "2355.20"], "2328.10", "BUY", "1"))
                )
                generated.append(
                    Path(create_signal_image("XAUUSD", "2335.50", ["2330", "2325", "2320"], "2342.00", "SELL", "1"))
                )
                if any(not path.is_file() or path.stat().st_size < 10_000 for path in generated):
                    raise RuntimeError("signal image renderer produced an invalid output")
            finally:
                for path in generated:
                    path.unlink(missing_ok=True)

            version = (project_root / "VERSION").read_text(encoding="utf-8").strip()
            print(f"BUILD CHECK OK: VordexFX {version}; handlers={handler_count}", flush=True)
        finally:
            for key, old_value in previous.items():
                if old_value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_value


def main() -> None:
    """Start the bot or run the deterministic offline build check."""
    check_mode = "--check" in sys.argv[1:] or "--build-check" in sys.argv[1:]
    try:
        if check_mode:
            run_build_check()
            return
        # Lazy import lets us report configuration/import failures as startup
        # errors instead of an unhelpful bare `main.py failed` message.
        run_bot()
    except KeyboardInterrupt:
        print("VordexFX stopped by operator.", file=sys.stderr, flush=True)
    except SystemExit:
        raise
    except BaseException as exc:  # startup/build boundary: always log root cause
        label = "BUILD CHECK ERROR" if check_mode else "STARTUP ERROR"
        print(f"{label} [{exc.__class__.__name__}]: {exc}", file=sys.stderr, flush=True)
        print(f"STARTUP HINT: {_startup_hint(exc)}", file=sys.stderr, flush=True)
        traceback.print_exc()
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
