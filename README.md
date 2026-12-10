# codex-mcp-bridge (Archived -> Merged into `ai-manju-infra`)

> **Archived / Deprecated**: This repository has been merged into `haxianhe/ai-manju-infra` (`L1` unified routing & MCP bridge infrastructure) and is no longer maintained separately.

A lightweight, **zero-dependency** MCP (Model Context Protocol) Stdio server that bridges your local **Codex CLI (`codex exec`)** into **Antigravity**, Cursor, Claude Desktop, or any MCP-compatible client.

## Why This Exists

Recent versions of OpenAI Codex CLI (e.g., `codex-cli 0.172.0+`) removed the older `codex mcp-server` subcommand (`codex mcp-server` now treats `mcp-server` as an interactive prompt and exits with `Error: stdin is not a terminal` when launched over stdio).

`codex-mcp-bridge` wraps the non-interactive **`codex exec` / `codex exec resume`** commands behind a clean, standard JSON-RPC 2.0 MCP Stdio server using pure Python standard library (`Python 3.9+`, zero `pip install` needed).

## Features

- **Zero dependencies**: Pure Python 3.9+ standard library; clone and run directly.
- **3 MCP Tools**:
  - `codex`: Run a new local Codex turn with optional `cwd`, `sandbox`, `images` (visual reference files via `-i`), `add_dirs`, `model`, `config_overrides`, and `timeout_seconds`.
  - `codex_reply`: Resume an existing Codex session by `session_id` (`codex exec resume --all`) for multi-turn iteration or image refinements.
  - `codex_health`: Instantly inspect local `codex` binary path, version, login status, and whether native `image_generation` is enabled.
- **Native GPT-Image friendly**: Automatically discovers newly created images under `$CODEX_HOME/generated_images/<session_id>/` and returns their absolute paths alongside Codex's text reply.
- **GUI-safe PATH handling**: Resolves `/opt/homebrew/bin/codex` and injects clean `PATH` + `CODEX_BIN` so GUI apps like Antigravity never fail with `ENOENT`.
- **Safe timeout cleanup**: Spawns Codex in its own process group and terminates cleanly on timeout.

## Quick Install for Antigravity

Clone this repository locally, then run the built-in installer to merge `local-codex` safely into `~/.gemini/config/mcp_config.json` (existing servers are preserved, and a `.bak` backup is created if the file is non-empty):

```bash
git clone git@github.com:haxianhe/codex-mcp-bridge.git ~/github/codex-mcp-bridge
cd ~/github/codex-mcp-bridge
python3 -m codex_mcp_bridge.installer
```

Preview without writing (`--dry-run`) or uninstall (`--uninstall`):

```bash
python3 -m codex_mcp_bridge.installer --dry-run
python3 -m codex_mcp_bridge.installer --uninstall
```

After installing, open **Antigravity → `...` (Additional Options) → MCP Servers** and refresh (or start a new conversation). You will see `local-codex` exposing `codex`, `codex_reply`, and `codex_health`.

## Manual `mcp_config.json` Configuration

Works with Antigravity (`~/.gemini/config/mcp_config.json`), Cursor, or Claude Desktop:

```json
{
  "mcpServers": {
    "local-codex": {
      "command": "/usr/bin/python3",
      "args": [
        "/Users/<you>/github/codex-mcp-bridge/bin/codex-mcp-bridge"
      ],
      "env": {
        "CODEX_BIN": "/opt/homebrew/bin/codex"
      }
    }
  }
}
```

## Example Usage in Antigravity

- **Health check**:
  > 调用 `local-codex` 的 `codex_health` 工具检查本机 Codex 状态。
- **Generate an image with reference photos and save locally**:
  > 调用 `local-codex` 的 `codex` 工具，把 `cwd` 设为当前项目目录，附带参考图 `/abs/path/ref.png`，让 Codex 使用它的 `image_generation` 能力生成一张 1:1 实拍头像并保存到 `/abs/path/output.png`。
- **Iterate in the same Codex session**:
  > 用上一步返回的 `session_id` 调用 `codex_reply`，让它把背景再调亮一点并重新保存。

## Development & Testing

Run the unit test suite:

```bash
python3 -m unittest discover -s tests -v
```

Smoke-test the live MCP stdio server directly:

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{}}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n' \
  | ./bin/codex-mcp-bridge
```

## License

MIT
