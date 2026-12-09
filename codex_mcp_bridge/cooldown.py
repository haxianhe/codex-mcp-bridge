"""Local 30-minute cooldown state helper for Antigravity built-in image-generator."""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_COOLDOWN_FILE = (
    Path.home() / ".gemini" / "config" / "state" / "image-generator-cooldown.json"
)
DEFAULT_COOLDOWN_MINUTES = 30


def _iso_local(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def check_cooldown(
    state_file: Path = DEFAULT_COOLDOWN_FILE,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Return whether the built-in image-generator cooldown marker is currently active."""
    current = time.time() if now is None else float(now)
    if not state_file.exists():
        return {
            "active": False,
            "recommended_channel": "image-generator",
            "fallback_chain": ["image-generator", "local-codex", "google-flow"],
            "blocked_channels": ["dreamina-canvas"],
            "remaining_seconds": 0,
            "state_file": str(state_file),
        }

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        expires_at_epoch = float(data.get("expires_at_epoch", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return {
            "active": False,
            "recommended_channel": "image-generator",
            "fallback_chain": ["image-generator", "local-codex", "google-flow"],
            "blocked_channels": ["dreamina-canvas"],
            "remaining_seconds": 0,
            "state_file": str(state_file),
            "note": "corrupted cooldown file ignored",
        }

    remaining = int(round(expires_at_epoch - current))
    if remaining > 0:
        return {
            "active": True,
            "recommended_channel": "local-codex",
            "task_routing": {
                "multi_angle_scene_or_storyboard_batch": "google-flow",
                "same_camera_local_edit_or_single": "local-codex",
            },
            "fallback_chain": ["local-codex", "google-flow"],
            "blocked_channels": ["dreamina-canvas"],
            "remaining_seconds": remaining,
            "triggered_at": data.get("triggered_at"),
            "expires_at": data.get("expires_at"),
            "reason": data.get("reason", ""),
            "state_file": str(state_file),
        }

    return {
        "active": False,
        "recommended_channel": "image-generator",
        "fallback_chain": ["image-generator", "local-codex", "google-flow"],
        "blocked_channels": ["dreamina-canvas"],
        "remaining_seconds": 0,
        "expired_at": data.get("expires_at"),
        "state_file": str(state_file),
    }


def mark_cooldown(
    state_file: Path = DEFAULT_COOLDOWN_FILE,
    *,
    minutes: int = DEFAULT_COOLDOWN_MINUTES,
    reason: str = "ResourceExhausted (HTTP 429)",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Record a local cooldown marker valid for `minutes` (default 30)."""
    current = time.time() if now is None else float(now)
    duration_minutes = max(1, int(minutes))
    expires_epoch = current + duration_minutes * 60

    payload: Dict[str, Any] = {
        "source": "image-generator",
        "reason": reason,
        "triggered_at": _iso_local(current),
        "expires_at": _iso_local(expires_epoch),
        "triggered_at_epoch": int(current),
        "expires_at_epoch": int(expires_epoch),
        "cooldown_minutes": duration_minutes,
    }
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


def clear_cooldown(state_file: Path = DEFAULT_COOLDOWN_FILE) -> bool:
    """Remove the local cooldown marker if present."""
    if state_file.exists():
        state_file.unlink()
        return True
    return False


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage the 30-minute local cooldown flag for Antigravity image-generator."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=DEFAULT_COOLDOWN_FILE,
        help=f"Cooldown marker JSON path (default: {DEFAULT_COOLDOWN_FILE})",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check", help="Check whether cooldown is active")
    p_mark = sub.add_parser("mark", help="Set cooldown marker")
    p_mark.add_argument("--minutes", type=int, default=DEFAULT_COOLDOWN_MINUTES)
    p_mark.add_argument("--reason", default="ResourceExhausted (HTTP 429)")
    sub.add_parser("clear", help="Remove cooldown marker")

    args = parser.parse_args(argv)
    if args.action == "check":
        print(json.dumps(check_cooldown(args.file), ensure_ascii=False, indent=2))
        return 0
    if args.action == "mark":
        print(
            json.dumps(
                mark_cooldown(args.file, minutes=args.minutes, reason=args.reason),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.action == "clear":
        removed = clear_cooldown(args.file)
        print(json.dumps({"cleared": removed, "state_file": str(args.file)}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
