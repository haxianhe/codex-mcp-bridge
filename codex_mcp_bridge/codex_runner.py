"""Subprocess runner and JSONL parser for local Codex CLI (`codex exec`)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VALID_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
DEFAULT_TIMEOUT_SECONDS = 300
MAX_TIMEOUT_SECONDS = 1800

COMMON_BIN_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    os.path.expanduser("~/.npm-global/bin"),
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/.volta/bin"),
)


@dataclass
class CodexResult:
    """Structured result from a single `codex exec` or `codex exec resume` call."""

    ok: bool
    exit_code: int
    session_id: Optional[str] = None
    message: str = ""
    generated_images: List[str] = field(default_factory=list)
    usage: Dict[str, Any] = field(default_factory=dict)
    stderr_tail: str = ""
    error: Optional[str] = None
    elapsed_seconds: float = 0.0
    command_preview: List[str] = field(default_factory=list)

    def format_text(self) -> str:
        """Render a clean, LLM-friendly response preserving metadata and output."""
        lines: List[str] = []
        if self.session_id:
            lines.append(f"session_id: {self.session_id}")
        if self.generated_images:
            lines.append("generated_images:")
            for img in self.generated_images:
                lines.append(f"  - {img}")
        if self.usage:
            in_tok = self.usage.get("input_tokens")
            out_tok = self.usage.get("output_tokens")
            if in_tok is not None or out_tok is not None:
                lines.append(
                    f"usage: input_tokens={in_tok}, output_tokens={out_tok}, "
                    f"elapsed={self.elapsed_seconds:.1f}s"
                )
        if lines:
            lines.append("")

        if self.ok:
            lines.append(self.message.strip() if self.message.strip() else "(empty response)")
        else:
            lines.append(f"Error: {self.error or f'codex exited with code {self.exit_code}'}")
            if self.message.strip():
                lines.append("")
                lines.append("Partial output:")
                lines.append(self.message.strip())
            if self.stderr_tail.strip():
                lines.append("")
                lines.append("stderr (tail):")
                lines.append(self.stderr_tail.strip())

        return "\n".join(lines).strip()


def build_clean_env(codex_bin: Optional[str] = None) -> Dict[str, str]:
    """Ensure PATH includes Homebrew/local user bin dirs when launched from GUI apps."""
    env = os.environ.copy()
    existing_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    extra_parts: List[str] = []
    if codex_bin:
        parent = os.path.dirname(os.path.abspath(codex_bin))
        if parent and parent not in existing_parts:
            extra_parts.append(parent)
    for d in COMMON_BIN_DIRS:
        if os.path.isdir(d) and d not in existing_parts and d not in extra_parts:
            extra_parts.append(d)
    if extra_parts:
        env["PATH"] = os.pathsep.join(extra_parts + existing_parts)
    return env


def resolve_codex_bin(explicit: Optional[str] = None) -> str:
    """Find the local `codex` binary reliably even under minimal GUI PATH."""
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin:
        candidates.append(env_bin)

    which_hit = shutil.which("codex")
    if which_hit:
        candidates.append(which_hit)

    for d in COMMON_BIN_DIRS:
        candidates.append(os.path.join(d, "codex"))

    for cand in candidates:
        expanded = os.path.expanduser(cand)
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return os.path.abspath(expanded)

    raise FileNotFoundError(
        "Could not locate executable `codex` CLI. Install Codex CLI or set CODEX_BIN."
    )


def _validate_images(images: Optional[Sequence[str]]) -> List[str]:
    resolved: List[str] = []
    if not images:
        return resolved
    for raw in images:
        p = Path(os.path.expanduser(str(raw))).resolve()
        if not p.is_file():
            raise ValueError(f"Reference image does not exist: {raw}")
        resolved.append(str(p))
    return resolved


def _validate_dirs(dirs: Optional[Sequence[str]], label: str) -> List[str]:
    resolved: List[str] = []
    if not dirs:
        return resolved
    for raw in dirs:
        p = Path(os.path.expanduser(str(raw))).resolve()
        if not p.is_dir():
            raise ValueError(f"{label} directory does not exist: {raw}")
        resolved.append(str(p))
    return resolved


def build_exec_command(
    codex_bin: str,
    *,
    cwd: Optional[str] = None,
    sandbox: str = "workspace-write",
    model: Optional[str] = None,
    images: Optional[Sequence[str]] = None,
    add_dirs: Optional[Sequence[str]] = None,
    config_overrides: Optional[Sequence[str]] = None,
    ephemeral: bool = False,
    skip_git_repo_check: bool = True,
    output_last_message_path: Optional[str] = None,
) -> List[str]:
    """Construct a safe `codex exec` argv reading prompt from stdin (`-`)."""
    if sandbox not in VALID_SANDBOXES:
        raise ValueError(f"Invalid sandbox '{sandbox}'. Must be one of: {', '.join(VALID_SANDBOXES)}")

    cmd: List[str] = [codex_bin, "exec"]

    if cwd:
        cwd_path = Path(os.path.expanduser(cwd)).resolve()
        if not cwd_path.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd}")
        cmd.extend(["-C", str(cwd_path)])

    cmd.extend(["-s", sandbox])

    if model:
        cmd.extend(["-m", str(model)])

    for img in _validate_images(images):
        cmd.extend(["-i", img])

    for extra_dir in _validate_dirs(add_dirs, "Writable add_dir"):
        cmd.extend(["--add-dir", extra_dir])

    if config_overrides:
        for kv in config_overrides:
            cmd.extend(["-c", str(kv)])

    if ephemeral:
        cmd.append("--ephemeral")

    if skip_git_repo_check:
        cmd.append("--skip-git-repo-check")

    if output_last_message_path:
        cmd.extend(["-o", output_last_message_path])

    # Place `--json` after repeatable `-i` options and terminate options with `-- -`
    # so `-` (read prompt from stdin) is never swallowed as an image path.
    cmd.extend(["--json", "--", "-"])
    return cmd


def build_resume_command(
    codex_bin: str,
    session_id: str,
    *,
    model: Optional[str] = None,
    images: Optional[Sequence[str]] = None,
    config_overrides: Optional[Sequence[str]] = None,
    skip_git_repo_check: bool = True,
    output_last_message_path: Optional[str] = None,
) -> List[str]:
    """Construct a safe `codex exec resume` argv reading prompt from stdin (`-`)."""
    if not session_id or not session_id.strip():
        raise ValueError("session_id is required for codex_reply")

    cmd: List[str] = [codex_bin, "exec", "resume", "--all"]

    if model:
        cmd.extend(["-m", str(model)])

    for img in _validate_images(images):
        cmd.extend(["-i", img])

    if config_overrides:
        for kv in config_overrides:
            cmd.extend(["-c", str(kv)])

    if skip_git_repo_check:
        cmd.append("--skip-git-repo-check")

    if output_last_message_path:
        cmd.extend(["-o", output_last_message_path])

    cmd.extend(["--json", "--", session_id.strip(), "-"])
    return cmd


def parse_jsonl_events(stdout_text: str) -> Tuple[Optional[str], List[str], Dict[str, Any], List[str]]:
    """Parse `codex exec --json` JSONL output robustly, ignoring stray non-JSON lines."""
    session_id: Optional[str] = None
    messages: List[str] = []
    usage: Dict[str, Any] = {}
    errors: List[str] = []

    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        ev_type = event.get("type")
        if ev_type == "thread.started" and isinstance(event.get("thread_id"), str):
            session_id = event["thread_id"]
        elif ev_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    messages.append(text)
        elif ev_type == "turn.completed":
            ev_usage = event.get("usage")
            if isinstance(ev_usage, dict):
                usage = ev_usage
        elif ev_type in ("error", "turn.failed"):
            err_msg = event.get("message")
            if not err_msg and isinstance(event.get("error"), dict):
                err_msg = event["error"].get("message")
            if err_msg:
                errors.append(str(err_msg))

    return session_id, messages, usage, errors


def _codex_home_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("CODEX_HOME", "~/.codex")))


def _discover_generated_images(
    session_id: Optional[str], since_epoch: float
) -> List[str]:
    """List images written under `$CODEX_HOME/generated_images/<session_id>/` during this turn."""
    if not session_id:
        return []
    gen_dir = _codex_home_dir() / "generated_images" / session_id
    if not gen_dir.is_dir():
        return []

    found: List[Tuple[float, str]] = []
    for child in gen_dir.rglob("*"):
        if child.is_file() and child.suffix.lower() in IMAGE_EXTENSIONS:
            try:
                mtime = child.stat().st_mtime
            except OSError:
                continue
            # Allow 2s filesystem clock slack
            if mtime >= since_epoch - 2.0:
                found.append((mtime, str(child.resolve())))

    found.sort(key=lambda pair: pair[0])
    return [path for _, path in found]


def _run_codex_process(
    cmd: List[str],
    prompt: str,
    *,
    env: Dict[str, str],
    cwd: Optional[str],
    timeout_seconds: int,
    output_last_message_path: str,
    known_session_id: Optional[str] = None,
) -> CodexResult:
    timeout = max(5, min(int(timeout_seconds), MAX_TIMEOUT_SECONDS))
    started_at = time.time()
    proc: Optional[subprocess.Popen[str]] = None

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        stdout_text, stderr_text = proc.communicate(input=prompt, timeout=timeout)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        if proc is not None:
            _terminate_process_group(proc)
            try:
                stdout_text, stderr_text = proc.communicate(timeout=5)
            except Exception:
                stdout_text, stderr_text = "", ""
        else:
            stdout_text, stderr_text = "", ""
        elapsed = time.time() - started_at
        session_id, messages, usage, _ = parse_jsonl_events(stdout_text)
        return CodexResult(
            ok=False,
            exit_code=-1,
            session_id=session_id or known_session_id,
            message="\n\n".join(messages),
            usage=usage,
            stderr_tail=_tail_lines(stderr_text, 25),
            error=f"Codex timed out after {timeout}s",
            elapsed_seconds=elapsed,
            command_preview=cmd,
        )
    except Exception as exc:
        return CodexResult(
            ok=False,
            exit_code=-1,
            session_id=known_session_id,
            error=f"Failed to execute codex: {exc}",
            elapsed_seconds=time.time() - started_at,
            command_preview=cmd,
        )

    elapsed = time.time() - started_at
    session_id, messages, usage, errors = parse_jsonl_events(stdout_text)
    final_session = session_id or known_session_id

    last_msg = ""
    if os.path.isfile(output_last_message_path):
        try:
            with open(output_last_message_path, "r", encoding="utf-8", errors="replace") as f:
                last_msg = f.read().strip()
        except OSError:
            last_msg = ""

    final_message = last_msg or ("\n\n".join(messages).strip())
    generated_images = _discover_generated_images(final_session, started_at)
    stderr_tail = _tail_lines(stderr_text, 25)

    ok = exit_code == 0 and not errors
    err_str: Optional[str] = None
    if not ok:
        err_str = "; ".join(errors) if errors else f"codex exited with status {exit_code}"

    return CodexResult(
        ok=ok,
        exit_code=exit_code,
        session_id=final_session,
        message=final_message,
        generated_images=generated_images,
        usage=usage,
        stderr_tail=stderr_tail,
        error=err_str,
        elapsed_seconds=elapsed,
        command_preview=cmd,
    )


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    time.sleep(0.5)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass


def _tail_lines(text: str, max_lines: int) -> str:
    if not text:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def run_codex(
    prompt: str,
    *,
    cwd: Optional[str] = None,
    sandbox: str = "workspace-write",
    model: Optional[str] = None,
    images: Optional[Sequence[str]] = None,
    add_dirs: Optional[Sequence[str]] = None,
    config_overrides: Optional[Sequence[str]] = None,
    ephemeral: bool = False,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    codex_bin: Optional[str] = None,
) -> CodexResult:
    """Start a new non-interactive Codex CLI turn."""
    if not prompt or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")

    resolved_bin = resolve_codex_bin(codex_bin)
    env = build_clean_env(resolved_bin)
    resolved_cwd = str(Path(os.path.expanduser(cwd)).resolve()) if cwd else None

    with tempfile.TemporaryDirectory(prefix="codex-mcp-") as tmpdir:
        out_path = os.path.join(tmpdir, "last_message.txt")
        cmd = build_exec_command(
            resolved_bin,
            cwd=resolved_cwd,
            sandbox=sandbox,
            model=model,
            images=images,
            add_dirs=add_dirs,
            config_overrides=config_overrides,
            ephemeral=ephemeral,
            output_last_message_path=out_path,
        )
        return _run_codex_process(
            cmd,
            prompt,
            env=env,
            cwd=resolved_cwd,
            timeout_seconds=timeout_seconds,
            output_last_message_path=out_path,
        )


def run_codex_reply(
    session_id: str,
    prompt: str,
    *,
    model: Optional[str] = None,
    images: Optional[Sequence[str]] = None,
    config_overrides: Optional[Sequence[str]] = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    codex_bin: Optional[str] = None,
) -> CodexResult:
    """Continue an existing Codex CLI session by `session_id`."""
    if not prompt or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")

    resolved_bin = resolve_codex_bin(codex_bin)
    env = build_clean_env(resolved_bin)

    with tempfile.TemporaryDirectory(prefix="codex-mcp-") as tmpdir:
        out_path = os.path.join(tmpdir, "last_message.txt")
        cmd = build_resume_command(
            resolved_bin,
            session_id,
            model=model,
            images=images,
            config_overrides=config_overrides,
            output_last_message_path=out_path,
        )
        return _run_codex_process(
            cmd,
            prompt,
            env=env,
            cwd=None,
            timeout_seconds=timeout_seconds,
            output_last_message_path=out_path,
            known_session_id=session_id.strip(),
        )


def check_health(codex_bin: Optional[str] = None) -> Dict[str, Any]:
    """Quickly inspect local Codex CLI path, version, login status, and image_generation."""
    info: Dict[str, Any] = {"ok": False}
    try:
        resolved = resolve_codex_bin(codex_bin)
    except FileNotFoundError as exc:
        info["error"] = str(exc)
        return info

    env = build_clean_env(resolved)
    info["codex_bin"] = resolved

    def _quick(args: List[str]) -> Tuple[int, str]:
        try:
            cp = subprocess.run(
                [resolved] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=10,
            )
            return cp.returncode, cp.stdout.strip()
        except Exception as exc:
            return -1, str(exc)

    vc, vout = _quick(["--version"])
    info["version"] = vout if vc == 0 else f"error({vc}): {vout}"

    lc, lout = _quick(["login", "status"])
    info["login_status"] = lout
    info["logged_in"] = lc == 0

    fc, fout = _quick(["features", "list"])
    img_gen_line = ""
    if fc == 0:
        for line in fout.splitlines():
            if line.strip().startswith("image_generation "):
                img_gen_line = line.strip()
                break
    info["image_generation_feature"] = img_gen_line or "unknown"
    info["ok"] = vc == 0 and lc == 0
    return info
