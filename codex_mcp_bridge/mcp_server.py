"""Zero-dependency MCP Stdio JSON-RPC 2.0 Server for local Codex CLI."""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any, Dict, IO, List, Optional

from . import __version__
from .codex_runner import (
    DEFAULT_TIMEOUT_SECONDS,
    VALID_SANDBOXES,
    check_health,
    run_codex,
    run_codex_reply,
)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "codex",
        "description": (
            "Run a new local Codex CLI session (`codex exec`) to handle coding, research, "
            "file editing, or native GPT-Image generation (specify the desired local output "
            "file path in `prompt` and pass `cwd` / `images` as needed). Returns `session_id` "
            "(usable with `codex_reply`), assistant response text, and any newly generated image paths."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Task instructions to send to local Codex.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional absolute working directory for Codex to operate in.",
                },
                "sandbox": {
                    "type": "string",
                    "enum": list(VALID_SANDBOXES),
                    "default": "workspace-write",
                    "description": (
                        "Codex sandbox mode. Use `workspace-write` (default) to let Codex save "
                        "files/generated images into `cwd`, or `read-only` for pure analysis."
                    ),
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of local image file paths to attach as visual reference.",
                },
                "add_dirs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional additional directories Codex is allowed to write to.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional Codex model override (defaults to ~/.codex/config.toml).",
                },
                "config_overrides": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional `key=value` TOML overrides passed via `-c`.",
                },
                "ephemeral": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, do not persist the session (cannot be resumed with `codex_reply`).",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "default": DEFAULT_TIMEOUT_SECONDS,
                    "minimum": 5,
                    "maximum": 1800,
                    "description": "Maximum seconds to wait before terminating the Codex process.",
                },
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "codex_reply",
        "description": (
            "Continue an existing local Codex CLI conversation by `session_id` "
            "(`codex exec resume`), ideal for multi-turn iteration, follow-up edits, or refining generated images."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "The `session_id` returned by a previous `codex` call.",
                },
                "prompt": {
                    "type": "string",
                    "description": "Follow-up prompt to send to the resumed Codex session.",
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of local image file paths to attach to this follow-up turn.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional Codex model override.",
                },
                "config_overrides": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional `key=value` TOML overrides passed via `-c`.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "default": DEFAULT_TIMEOUT_SECONDS,
                    "minimum": 5,
                    "maximum": 1800,
                    "description": "Maximum seconds to wait before terminating the Codex process.",
                },
            },
            "required": ["session_id", "prompt"],
        },
    },
    {
        "name": "codex_health",
        "description": (
            "Verify local Codex CLI installation path, version, ChatGPT/API login status, "
            "and whether native `image_generation` is enabled."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


def _log(msg: str) -> None:
    sys.stderr.write(f"[codex-mcp-bridge] {msg}\n")
    sys.stderr.flush()


def _jsonrpc_result(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


class CodexMcpServer:
    """Handles MCP JSON-RPC 2.0 requests over stdio."""

    def __init__(self, codex_bin: Optional[str] = None) -> None:
        self.codex_bin = codex_bin
        self.protocol_version = SUPPORTED_PROTOCOL_VERSIONS[0]

    def handle_message(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process one JSON-RPC message; return None for notifications."""
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object")

        method = payload.get("method")
        req_id = payload.get("id")
        is_notification = "id" not in payload
        params = payload.get("params") or {}

        if not isinstance(method, str):
            if is_notification:
                return None
            return _jsonrpc_error(req_id, -32600, "Invalid Request: missing string method")

        # Notifications do not receive a JSON-RPC response
        if is_notification:
            if method == "notifications/initialized":
                _log("Client initialized")
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion") if isinstance(params, dict) else None
            if isinstance(client_version, str) and client_version in SUPPORTED_PROTOCOL_VERSIONS:
                chosen = client_version
            else:
                chosen = SUPPORTED_PROTOCOL_VERSIONS[-1]
            self.protocol_version = chosen
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": chosen,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "codex-mcp-bridge",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": TOOLS_SCHEMA})

        if method == "resources/list":
            return _jsonrpc_result(req_id, {"resources": []})

        if method == "prompts/list":
            return _jsonrpc_result(req_id, {"prompts": []})

        if method == "tools/call":
            if not isinstance(params, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid params: name/arguments malformed")
            return _jsonrpc_result(req_id, self._dispatch_tool(tool_name, arguments))

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if name == "codex_health":
                info = check_health(codex_bin=self.codex_bin)
                return {
                    "content": [{"type": "text", "text": json.dumps(info, ensure_ascii=False, indent=2)}],
                    "isError": not bool(info.get("ok")),
                }

            if name == "codex":
                prompt = args.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    return self._tool_error("Missing required string parameter `prompt`.")

                result = run_codex(
                    prompt,
                    cwd=args.get("cwd"),
                    sandbox=args.get("sandbox", "workspace-write"),
                    model=args.get("model"),
                    images=args.get("images"),
                    add_dirs=args.get("add_dirs"),
                    config_overrides=args.get("config_overrides"),
                    ephemeral=bool(args.get("ephemeral", False)),
                    timeout_seconds=int(args.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)),
                    codex_bin=self.codex_bin,
                )
                return {
                    "content": [{"type": "text", "text": result.format_text()}],
                    "isError": not result.ok,
                }

            if name == "codex_reply":
                session_id = args.get("session_id")
                prompt = args.get("prompt")
                if not isinstance(session_id, str) or not session_id.strip():
                    return self._tool_error("Missing required string parameter `session_id`.")
                if not isinstance(prompt, str) or not prompt.strip():
                    return self._tool_error("Missing required string parameter `prompt`.")

                result = run_codex_reply(
                    session_id,
                    prompt,
                    model=args.get("model"),
                    images=args.get("images"),
                    config_overrides=args.get("config_overrides"),
                    timeout_seconds=int(args.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)),
                    codex_bin=self.codex_bin,
                )
                return {
                    "content": [{"type": "text", "text": result.format_text()}],
                    "isError": not result.ok,
                }

            return self._tool_error(f"Unknown tool: {name}")
        except (ValueError, FileNotFoundError) as exc:
            return self._tool_error(str(exc))
        except Exception as exc:
            _log(f"Unhandled error in tool `{name}`:\n{traceback.format_exc()}")
            return self._tool_error(f"Internal bridge error: {exc}")

    @staticmethod
    def _tool_error(message: str) -> Dict[str, Any]:
        return {
            "content": [{"type": "text", "text": f"Error: {message}"}],
            "isError": True,
        }

    def serve_forever(
        self,
        in_stream: Optional[IO[str]] = None,
        out_stream: Optional[IO[str]] = None,
    ) -> None:
        inp = in_stream or sys.stdin
        out = out_stream or sys.stdout

        for raw_line in inp:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
                self._write(out, resp)
                continue

            resp = self.handle_message(payload)
            if resp is not None:
                self._write(out, resp)

    @staticmethod
    def _write(out: IO[str], message: Dict[str, Any]) -> None:
        out.write(json.dumps(message, ensure_ascii=False) + "\n")
        out.flush()


def main() -> None:
    server = CodexMcpServer()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
