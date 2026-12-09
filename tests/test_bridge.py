"""Unit tests for codex-mcp-bridge (zero external dependencies)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from codex_mcp_bridge.codex_runner import (
    CodexResult,
    _discover_generated_images,
    build_exec_command,
    build_resume_command,
    parse_jsonl_events,
)
from codex_mcp_bridge.cooldown import check_cooldown, clear_cooldown, mark_cooldown
from codex_mcp_bridge.installer import (
    install_to_config,
    load_mcp_config,
    uninstall_from_config,
)
from codex_mcp_bridge.mcp_server import CodexMcpServer


class TestCommandBuilders(unittest.TestCase):
    def test_build_exec_command_full(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            img = Path(tmpdir) / "ref.png"
            img.write_bytes(b"\x89PNG\r\n")
            extra_dir = Path(tmpdir) / "out"
            extra_dir.mkdir()

            cmd = build_exec_command(
                "/opt/homebrew/bin/codex",
                cwd=tmpdir,
                sandbox="workspace-write",
                model="gpt-6.1-sol",
                images=[str(img)],
                add_dirs=[str(extra_dir)],
                config_overrides=['model_reasoning_effort="medium"'],
                ephemeral=True,
                output_last_message_path="/tmp/last.txt",
            )
            self.assertEqual(cmd[0:2], ["/opt/homebrew/bin/codex", "exec"])
            self.assertIn("-C", cmd)
            self.assertIn("-s", cmd)
            self.assertIn("workspace-write", cmd)
            self.assertIn("-i", cmd)
            self.assertIn(str(img.resolve()), cmd)
            self.assertIn("--add-dir", cmd)
            self.assertIn("--ephemeral", cmd)
            # Ensure `--json -- -` terminates options after `-i`
            self.assertEqual(cmd[-3:], ["--json", "--", "-"])

    def test_build_exec_rejects_invalid_sandbox(self) -> None:
        with self.assertRaises(ValueError):
            build_exec_command("/opt/homebrew/bin/codex", sandbox="invalid-mode")

    def test_build_exec_rejects_missing_image(self) -> None:
        with self.assertRaises(ValueError):
            build_exec_command(
                "/opt/homebrew/bin/codex",
                images=["/nonexistent/path/to/image.png"],
            )

    def test_build_resume_command(self) -> None:
        cmd = build_resume_command(
            "/opt/homebrew/bin/codex",
            "01a23e7b-5566-78c3-b847-8f117882205d",
            model="gpt-6.1-sol",
            output_last_message_path="/tmp/last.txt",
        )
        self.assertEqual(cmd[0:4], ["/opt/homebrew/bin/codex", "exec", "resume", "--all"])
        self.assertEqual(
            cmd[-4:],
            ["--json", "--", "01a23e7b-5566-78c3-b847-8f117882205d", "-"],
        )


class TestJsonlParserAndImageDiscovery(unittest.TestCase):
    def test_parse_jsonl_tolerates_non_json_lines(self) -> None:
        raw = "\n".join(
            [
                "2026-12-04T00:36:40Z WARN stray log line",
                '{"type":"thread.started","thread_id":"sid-1234"}',
                '{"type":"turn.started"}',
                '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"Hello from Codex"}}',
                '{"type":"turn.completed","usage":{"input_tokens":100,"output_tokens":12}}',
            ]
        )
        sid, msgs, usage, errs = parse_jsonl_events(raw)
        self.assertEqual(sid, "sid-1234")
        self.assertEqual(msgs, ["Hello from Codex"])
        self.assertEqual(usage["output_tokens"], 12)
        self.assertEqual(errs, [])

    def test_discover_generated_images_filters_by_time(self) -> None:
        with tempfile.TemporaryDirectory() as fake_home:
            sid = "thread-abc"
            gen_dir = Path(fake_home) / "generated_images" / sid
            gen_dir.mkdir(parents=True)
            old_img = gen_dir / "old.png"
            old_img.write_bytes(b"old")
            old_ts = time.time() - 3600
            os.utime(old_img, (old_ts, old_ts))

            since = time.time()
            new_img = gen_dir / "new.png"
            new_img.write_bytes(b"new")

            with mock.patch.dict(os.environ, {"CODEX_HOME": fake_home}):
                found = _discover_generated_images(sid, since)

            self.assertEqual(found, [str(new_img.resolve())])


class TestMcpProtocol(unittest.TestCase):
    def _send_lines(self, server: CodexMcpServer, messages: list) -> list:
        inp = io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n")
        out = io.StringIO()
        server.serve_forever(in_stream=inp, out_stream=out)
        return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    def test_handshake_and_tools_list(self) -> None:
        server = CodexMcpServer()
        responses = self._send_lines(
            server,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
                {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
            ],
        )
        # Notification produces no response -> 5 responses total
        self.assertEqual(len(responses), 5)
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "codex-mcp-bridge")
        self.assertEqual(responses[1]["result"], {})
        tool_names = [t["name"] for t in responses[2]["result"]["tools"]]
        self.assertEqual(tool_names, ["codex", "codex_reply", "codex_health"])
        self.assertEqual(responses[3]["result"], {"resources": []})
        self.assertEqual(responses[4]["result"], {"prompts": []})

    def test_tools_call_codex_mocked(self) -> None:
        server = CodexMcpServer()
        fake = CodexResult(
            ok=True,
            exit_code=0,
            session_id="sid-999",
            message="Saved image to /tmp/cat.png",
            generated_images=["/tmp/cat.png"],
            usage={"input_tokens": 50, "output_tokens": 10},
            elapsed_seconds=1.2,
        )
        with mock.patch("codex_mcp_bridge.mcp_server.run_codex", return_value=fake):
            resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "codex",
                        "arguments": {"prompt": "draw a cat"},
                    },
                }
            )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        text = resp["result"]["content"][0]["text"]
        self.assertIn("session_id: sid-999", text)
        self.assertIn("/tmp/cat.png", text)
        self.assertIn("Saved image to /tmp/cat.png", text)

    def test_unknown_method_returns_jsonrpc_error(self) -> None:
        server = CodexMcpServer()
        resp = server.handle_message({"jsonrpc": "2.0", "id": 99, "method": "nonexistent/foo"})
        assert resp is not None
        self.assertEqual(resp["error"]["code"], -32601)


class TestInstaller(unittest.TestCase):
    def test_install_preserves_existing_servers_and_uninstalls_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "mcp_config.json"
            cfg.write_text(
                json.dumps({"mcpServers": {"other-server": {"command": "echo"}}}),
                encoding="utf-8",
            )
            fake_codex = Path(tmpdir) / "codex"
            fake_codex.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_codex.chmod(0o755)

            install_to_config(cfg, server_name="local-codex", codex_bin=str(fake_codex))
            loaded = load_mcp_config(cfg)
            self.assertIn("other-server", loaded["mcpServers"])
            self.assertIn("local-codex", loaded["mcpServers"])
            self.assertEqual(
                os.path.realpath(loaded["mcpServers"]["local-codex"]["env"]["CODEX_BIN"]),
                os.path.realpath(str(fake_codex)),
            )
            self.assertTrue((Path(tmpdir) / "mcp_config.json.bak").exists())

            removed = uninstall_from_config(cfg, server_name="local-codex")
            self.assertTrue(removed)
            loaded2 = load_mcp_config(cfg)
            self.assertIn("other-server", loaded2["mcpServers"])
            self.assertNotIn("local-codex", loaded2["mcpServers"])


class TestCooldownHelper(unittest.TestCase):
    def test_cooldown_lifecycle_30_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            flag = Path(tmpdir) / "image-generator-cooldown.json"
            t0 = 1_796_340_000.0

            st0 = check_cooldown(flag, now=t0)
            self.assertFalse(st0["active"])
            self.assertEqual(st0["recommended_channel"], "image-generator")
            self.assertEqual(st0["fallback_chain"], ["image-generator", "local-codex", "google-flow"])
            self.assertEqual(st0["blocked_channels"], ["dreamina-canvas"])

            mark_cooldown(flag, minutes=30, reason="HTTP 429", now=t0)
            st_mid = check_cooldown(flag, now=t0 + 15 * 60)
            self.assertTrue(st_mid["active"])
            self.assertEqual(st_mid["recommended_channel"], "local-codex")
            self.assertEqual(st_mid["fallback_chain"], ["local-codex", "google-flow"])
            self.assertEqual(st_mid["remaining_seconds"], 15 * 60)

            st_after = check_cooldown(flag, now=t0 + 30 * 60 + 1)
            self.assertFalse(st_after["active"])
            self.assertEqual(st_after["recommended_channel"], "image-generator")

            self.assertTrue(clear_cooldown(flag))
            self.assertFalse(flag.exists())


if __name__ == "__main__":
    unittest.main()
