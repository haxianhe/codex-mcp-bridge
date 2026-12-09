"""Safe installer/uninstaller for Antigravity (or custom) mcp_config.json."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .codex_runner import COMMON_BIN_DIRS, resolve_codex_bin

DEFAULT_ANTIGRAVITY_MCP_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def build_server_entry(
    *,
    python_bin: Optional[str] = None,
    codex_bin: Optional[str] = None,
    entry_script: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a GUI-safe Antigravity mcpServers entry using absolute paths."""
    resolved_python = os.path.abspath(python_bin or sys.executable)
    resolved_codex = resolve_codex_bin(codex_bin)
    script_path = (entry_script or (_repo_root() / "bin" / "codex-mcp-bridge")).resolve()

    path_parts = [os.path.dirname(resolved_codex)]
    for d in COMMON_BIN_DIRS:
        if os.path.isdir(d) and d not in path_parts:
            path_parts.append(d)
    for sys_d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        if sys_d not in path_parts:
            path_parts.append(sys_d)

    return {
        "command": resolved_python,
        "args": [str(script_path)],
        "env": {
            "CODEX_BIN": resolved_codex,
            "PATH": os.pathsep.join(path_parts),
        },
    }


def load_mcp_config(config_path: Path) -> Dict[str, Any]:
    if not config_path.exists():
        return {"mcpServers": {}}
    raw = config_path.read_text(encoding="utf-8").strip()
    if not raw:
        return {"mcpServers": {}}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{config_path} must contain a JSON object at top level")
    if "mcpServers" not in data or data["mcpServers"] is None:
        data["mcpServers"] = {}
    if not isinstance(data["mcpServers"], dict):
        raise ValueError(f"`mcpServers` in {config_path} must be a JSON object")
    return data


def install_to_config(
    config_path: Path = DEFAULT_ANTIGRAVITY_MCP_CONFIG,
    *,
    server_name: str = "local-codex",
    python_bin: Optional[str] = None,
    codex_bin: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Merge `server_name` into mcp_config.json without touching other servers."""
    config = load_mcp_config(config_path)
    entry = build_server_entry(python_bin=python_bin, codex_bin=codex_bin)
    config["mcpServers"][server_name] = entry

    if not dry_run:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if config_path.exists() and config_path.stat().st_size > 0:
            backup = config_path.with_suffix(config_path.suffix + ".bak")
            shutil.copy2(config_path, backup)
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return config


def uninstall_from_config(
    config_path: Path = DEFAULT_ANTIGRAVITY_MCP_CONFIG,
    *,
    server_name: str = "local-codex",
    dry_run: bool = False,
) -> bool:
    """Remove `server_name` from mcp_config.json if present."""
    if not config_path.exists():
        return False
    config = load_mcp_config(config_path)
    if server_name not in config["mcpServers"]:
        return False
    del config["mcpServers"][server_name]
    if not dry_run:
        backup = config_path.with_suffix(config_path.suffix + ".bak")
        shutil.copy2(config_path, backup)
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return True


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install or uninstall codex-mcp-bridge into Antigravity mcp_config.json"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_ANTIGRAVITY_MCP_CONFIG,
        help=f"Target mcp_config.json path (default: {DEFAULT_ANTIGRAVITY_MCP_CONFIG})",
    )
    parser.add_argument(
        "--name",
        default="local-codex",
        help="Server key under mcpServers (default: local-codex)",
    )
    parser.add_argument("--codex-bin", default=None, help="Explicit path to codex binary")
    parser.add_argument("--python-bin", default=None, help="Explicit path to python3 binary")
    parser.add_argument("--dry-run", action="store_true", help="Print resulting config without writing")
    parser.add_argument("--uninstall", action="store_true", help="Remove the server entry")
    args = parser.parse_args(argv)

    if args.uninstall:
        removed = uninstall_from_config(args.config, server_name=args.name, dry_run=args.dry_run)
        print(
            f"{'[dry-run] ' if args.dry_run else ''}"
            f"{'Removed' if removed else 'Not found'}: {args.name} in {args.config}"
        )
        return 0

    updated = install_to_config(
        args.config,
        server_name=args.name,
        python_bin=args.python_bin,
        codex_bin=args.codex_bin,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        print(json.dumps(updated, ensure_ascii=False, indent=2))
    else:
        print(f"Installed `{args.name}` into {args.config}")
        print(json.dumps(updated["mcpServers"][args.name], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
