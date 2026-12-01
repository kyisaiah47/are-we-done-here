#!/usr/bin/env python3
"""are-we-done-here: session completion audit and self-close for Claude Code and Codex.

Subcommands
  find     Print the transcript path of the session this process runs in.
  digest   Read the whole transcript and print an evidence ledger: every user
           request, promises, failures, background work, edited repos and their
           live git state. Exit 0 when no mechanical blocker was found, 3 when
           at least one was.
  close    End the CLI session this process runs in (and only that one) with
           SIGTERM after a short delay. --dry-run shows the plan and signals
           nothing.

Standard library only. Python 3.8+.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

VERSION = "0.1.0"
BLOCKER_EXIT = 3

# --------------------------------------------------------------------------
# process tree
# --------------------------------------------------------------------------

DENY_BASENAMES = {
    "launchd", "init", "systemd", "login", "sshd", "Terminal", "iTerm2",
    "tmux", "screen", "zsh", "-zsh", "bash", "-bash", "sh", "-sh", "fish",
    "-fish", "dash", "ksh", "tcsh", "csh", "kitty", "wezterm-gui", "alacritty",
    "ghostty", "Code Helper", "Electron", "WindowServer",
}


def ps_info(pid: int) -> dict | None:
    """Return {pid, ppid, uid, comm, args, lstart, tty} for pid, or None."""
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=,uid=,tty=", "-p", str(pid)],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if not out:
            return None
        ppid, uid, tty = (out.split() + ["", "", ""])[:3]

        def one(field: str) -> str:
            return subprocess.run(
                ["ps", "-o", f"{field}=", "-p", str(pid)],
                capture_output=True, text=True, timeout=10,
            ).stdout.strip()

        return {
            "pid": pid,
            "ppid": int(ppid),
            "uid": int(uid),
            "tty": tty,
            "comm": one("comm"),
            "args": one("args"),
            "lstart": one("lstart"),
        }
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def ancestors(start: int | None = None) -> list[dict]:
    """Ancestors of this process, nearest first (excludes this process)."""
    chain = []
    pid = start if start is not None else os.getppid()
    seen = set()
    while pid and pid > 1 and pid not in seen:
        seen.add(pid)
        info = ps_info(pid)
        if not info:
            break
        chain.append(info)
        pid = info["ppid"]
    return chain


def cli_kind(info: dict) -> str | None:
    """Classify a process as the 'claude' or 'codex' CLI, or None."""
    comm = info.get("comm", "")
    base = os.path.basename(comm)
    args = info.get("args", "")
    if base in DENY_BASENAMES:
        return None
    if base == "claude" or "/claude/versions/" in comm:
        return "claude"
    if base == "codex":
        return "codex"
    if base in ("node", "bun") and re.search(r"@anthropic-ai/claude-code|/bin/claude(\s|$)", args):
        return "claude"
    return None


def resolve_target(chain: list[dict] | None = None) -> dict:
    """Find the nearest CLI ancestor and decide whether it is safe to signal."""
    chain = ancestors() if chain is None else chain
    target = None
    for info in chain:
        kind = cli_kind(info)
        if kind:
            target = dict(info, kind=kind)
            break
    plan = {"target": target, "refusals": [], "chain": [
        {"pid": c["pid"], "comm": c["comm"]} for c in chain[:8]
    ]}
    r = plan["refusals"]
    if not target:
        r.append("no Claude Code or Codex process among this process's ancestors")
        return plan
    pid = target["pid"]
    if pid <= 1 or pid == os.getpid():
        r.append(f"refusing pid {pid}")
    if target["uid"] != os.getuid():
        r.append("target belongs to another user")
    if os.path.basename(target["comm"]) in DENY_BASENAMES:
        r.append(f"target is a shell or terminal ({target['comm']})")
    if target["kind"] == "claude":
        env_pid = os.environ.get("CLAUDE_PID")
        if not (env_pid or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDECODE")):
            r.append("no Claude Code session environment present")
        if env_pid and env_pid.isdigit() and int(env_pid) != pid:
            r.append(f"CLAUDE_PID={env_pid} disagrees with nearest Claude ancestor {pid}")
    if target["kind"] == "codex" and not (os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")):
        r.append("no Codex thread environment (CODEX_THREAD_ID) present")
    return plan


def runtime() -> str | None:
    """The CLI this process runs under: nearest ancestor wins over env vars."""
    forced = os.environ.get("AWDH_RUNTIME")
    if forced in ("claude", "codex"):
        return forced
    for info in ancestors():
        kind = cli_kind(info)
        if kind:
            return kind
    if os.environ.get("CODEX_THREAD_ID"):
        return "codex"
    if os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDECODE"):
        return "claude"
    return None


# --------------------------------------------------------------------------
# transcript discovery
# --------------------------------------------------------------------------

def claude_config_dirs() -> list[Path]:
    dirs = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        dirs.append(Path(env).expanduser())
    dirs.append(Path.home() / ".claude")
    for extra in sorted(Path.home().glob(".claude-*")):
        if extra.is_dir():
            dirs.append(extra)
    out, seen = [], set()
    for d in dirs:
        try:
            key = d.resolve()
        except OSError:
            continue
        if key not in seen and (d / "projects").is_dir():
            seen.add(key)
            out.append(d)
    return out


def cwd_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def find_claude_transcript(cwd: str) -> Path | None:
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID")
    dirs = claude_config_dirs()
    if sid:
        for d in dirs:
            hits = glob.glob(str(d / "projects" / "*" / f"{sid}.jsonl"))
            if hits:
                return Path(hits[0])
    for d in dirs:
        proj = d / "projects" / cwd_slug(cwd)
        files = sorted(proj.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        if files:
            return files[0]
    return None


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()


def find_codex_transcript(cwd: str) -> Path | None:
    tid = os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")
    root = codex_home() / "sessions"
    if tid:
        hits = glob.glob(str(root / "**" / f"rollout-*{tid}.jsonl"), recursive=True)
        if hits:
            return Path(hits[0])
    files = sorted(glob.glob(str(root / "**" / "rollout-*.jsonl"), recursive=True),
                   key=os.path.getmtime, reverse=True)[:50]
    for f in files:
        try:
            with open(f) as fh:
                first = json.loads(fh.readline())
            if first.get("payload", {}).get("cwd") == cwd:
                return Path(f)
        except (OSError, ValueError):
            continue
    return None


def find_transcript(kind: str | None, cwd: str) -> tuple[str | None, Path | None]:
    if kind == "codex":
        return kind, find_codex_transcript(cwd)
    if kind == "claude":
        return kind, find_claude_transcript(cwd)
    p = find_claude_transcript(cwd)
    if p:
        return "claude", p
    p = find_codex_transcript(cwd)
    return ("codex", p) if p else (None, None)


# --------------------------------------------------------------------------
# parsing helpers
# --------------------------------------------------------------------------

SELF_INVOKE = re.compile(r"are[-\s]+we[-\s]+done[-\s]+here", re.I)
PROMISE = re.compile(
    r"(?:\bI['’]ll\b|\bI will\b|\bI['’]m going to\b|\bnext,? I\b|\blet me\b(?! know)|"
    r"\bstill need(?:s)? to\b|\bTODO\b|\bfollow[- ]up\b|\blater\b|\bafter (?:this|that)\b|"
    r"\bremaining\b|\bnot yet\b|\bhaven['’]t\b|\bwill (?:do|add|fix|update|run|push|commit)\b)",
    re.I,
)
TEST_CMD = re.compile(
    r"\b(pytest|py\.test|unittest|npm (?:run )?test|pnpm (?:run )?test|yarn test|bun test|"
    r"jest|vitest|mocha|go test|cargo test|make (?:test|check)|node --test|rspec|phpunit|"
    r"ctest|tox|nox|playwright test|deno test|swift test|gradle test|mvn test|run_tests?|test_\w+\.py|tests?/\S+\.(?:py|sh|mjs|js|ts))\b"
)
BG_STARTED = re.compile(r"(?:running in background with ID:|moved to the background \(ID:)\s*([A-Za-z0-9_-]+)")
TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")
TASK_STATUS = re.compile(r"<status>([^<]+)</status>")
EXIT_CODE = re.compile(r"(?:Exit code[: ]\s*|\"exit_code\"\s*:\s*|exited with code\s+|exit status\s+)(-?\d+)", re.I)
PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
PATH_TOKEN = re.compile(r"(?:`([^`\n]{2,120})`)|((?:[\w.-]+/)+[\w.-]+\.\w{1,8})|(\b[\w-]+\.(?:md|py|js|mjs|ts|tsx|json|yaml|yml|toml|sh|css|html|sql|txt)\b)")
FILE_LIKE = re.compile(r"\.\w{1,8}$")
IMPERATIVE = re.compile(r"\b(add|update|fix|change|create|write|rename|remove|delete|edit|commit|push|run|test|"
                        r"implement|build|make|refactor|move|bump|document|install|deploy|publish|also)\b", re.I)
QUESTION_END = re.compile(r"\?\s*$")


def short(text: str, n: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def sentences_with_promises(text: str) -> list[str]:
    out = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        s = s.strip(" -*")
        if len(s) > 8 and PROMISE.search(s):
            out.append(short(s, 200))
    return out


def tokens_of(text: str) -> set[str]:
    toks = set()
    for m in PATH_TOKEN.finditer(text or ""):
        tok = next(g for g in m.groups() if g)
        tok = tok.strip().strip("./")
        if 2 < len(tok) <= 120 and " " not in tok:
            toks.add(tok)
    return toks


class Ledger:
    def __init__(self, runtime_name: str, path: Path):
        self.runtime = runtime_name
        self.path = str(path)
        self.session_id = None
        self.requests: list[dict] = []      # every human request
        self.assistant: list[dict] = []     # assistant text turns
        self.tools: list[dict] = []         # tool calls with outcome
        self.background: dict[str, dict] = {}
        self.interruptions: list[dict] = []
        self.compactions: list[dict] = []
        self.cwds: list[str] = []
        self.edited: list[str] = []

    def add_cwd(self, cwd):
        if cwd and cwd not in self.cwds:
            self.cwds.append(cwd)

    def add_request(self, line, ts, text, source):
        text = text if isinstance(text, str) else _claude_text(text) if isinstance(text, list) else ""
        if not text.strip():
            return
        self.requests.append({
            "n": len(self.requests) + 1, "line": line, "ts": ts, "text": text,
            "source": source, "self_invocation": False,
        })

    def mark_self_invocations(self):
        """Only the trailing run of requests that invoke this skill is excluded.
        An earlier message that merely mentions the phrase is a real request."""
        for r in reversed(self.requests):
            t = r["text"].strip()
            explicit = re.match(r"^[/$]?(?:[\w-]+:)?are-we-done-here\b", t, re.I)
            if SELF_INVOKE.search(t) and (explicit or len(t) <= 80):
                r["self_invocation"] = True
            else:
                break

    def current_request(self) -> int:
        return self.requests[-1]["n"] if self.requests else 0


# --------------------------------------------------------------------------
# Claude Code transcript
# --------------------------------------------------------------------------

def _claude_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content
                         if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _result_text(block) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
    return ""


def parse_claude(path: Path) -> Ledger:
    led = Ledger("claude", path)
    pending: dict[str, dict] = {}
    with open(path, errors="replace") as fh:
        for ln, raw in enumerate(fh, 1):
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            led.session_id = led.session_id or o.get("sessionId")
            led.add_cwd(o.get("cwd"))
            t = o.get("type")
            ts = o.get("timestamp")
            if t == "attachment":
                a = o.get("attachment") or {}
                if a.get("type") == "queued_command":
                    # A queued message with an image or file arrives as a list of content blocks.
                    prompt = _claude_text(a.get("prompt") or "")
                    origin = (a.get("origin") or {}).get("kind")
                    if origin == "human" and "<task-notification>" not in prompt:
                        led.add_request(ln, a.get("timestamp") or ts, prompt, "queued message")
                    else:
                        _claude_notification(led, prompt, ln)
                elif a.get("type") == "environment":
                    led.add_cwd((a.get("snapshot") or {}).get("workingDirectory"))
                continue
            if t == "user":
                msg = o.get("message") or {}
                content = msg.get("content")
                if o.get("isCompactSummary"):
                    led.compactions.append({"line": ln, "ts": ts, "text": short(_claude_text(content), 600)})
                    continue
                if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
                    for b in content:
                        if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                            continue
                        call = pending.pop(b.get("tool_use_id"), None)
                        text = _result_text(b)
                        tur = o.get("toolUseResult")
                        _claude_tool_result(led, call, b, text, tur, ln)
                    continue
                text = _claude_text(content)
                origin = (o.get("origin") or {}).get("kind")
                if "<task-notification>" in text:
                    _claude_notification(led, text, ln)
                    continue
                if text.strip().startswith("[Request interrupted"):
                    led.interruptions.append({"line": ln, "ts": ts, "request": led.current_request()})
                    continue
                if o.get("isMeta") or origin not in (None, "human"):
                    continue
                if origin is None and text.lstrip().startswith(("<local-command", "<command-stdout", "Caveat:", "<system-reminder")):
                    continue
                m = re.search(r"<command-name>([^<]*)</command-name>.*?<command-args>(.*?)</command-args>", text, re.S)
                if m:
                    text = f"{m.group(1).strip()} {m.group(2).strip()}".strip()
                led.add_request(ln, ts, text, o.get("promptSource") or "typed")
                continue
            if t == "assistant":
                msg = o.get("message") or {}
                for b in msg.get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text", "").strip():
                        led.assistant.append({"line": ln, "ts": ts, "text": b["text"], "request": led.current_request()})
                    elif b.get("type") == "tool_use":
                        inp = b.get("input") or {}
                        call = {
                            "id": b.get("id"), "name": b.get("name"), "input": inp, "line": ln, "ts": ts,
                            "request": led.current_request(), "summary": _claude_tool_summary(b.get("name"), inp),
                        }
                        led.tools.append(call)
                        pending[b.get("id")] = call
                        fp = inp.get("file_path") or inp.get("notebook_path")
                        if b.get("name") in ("Edit", "Write", "NotebookEdit", "MultiEdit") and fp:
                            if fp not in led.edited:
                                led.edited.append(fp)
                continue
    return led


def _claude_tool_summary(name, inp) -> str:
    if name == "Bash":
        return short(inp.get("command", ""), 160)
    if name in ("Edit", "Write", "Read", "NotebookEdit", "MultiEdit"):
        return inp.get("file_path") or inp.get("notebook_path") or ""
    if name == "Agent":
        return short(inp.get("description") or inp.get("prompt", ""), 120)
    return short(json.dumps(inp)[:200], 160)


def _claude_tool_result(led, call, block, text, tur, ln):
    if not call:
        return
    call["result_line"] = ln
    is_err = bool(block.get("is_error"))
    m = EXIT_CODE.search(text[:400])
    code = int(m.group(1)) if m else (1 if is_err else 0)
    if isinstance(tur, dict) and tur.get("interrupted"):
        is_err = True
    call["ok"] = not is_err and code == 0
    call["error"] = short(text, 240) if not call["ok"] else ""
    bg = BG_STARTED.search(text)
    if bg:
        led.background[bg.group(1)] = {"id": bg.group(1), "what": call["summary"], "line": call["line"],
                                     "request": call["request"], "status": "running"}
    if call["name"] == "Agent" and isinstance(tur, dict) and tur.get("isAsync") and tur.get("agentId"):
        aid = tur["agentId"]
        led.background[aid] = {"id": aid, "what": "agent: " + call["summary"], "line": call["line"],
                               "request": call["request"], "status": "running"}
    if call["name"] in ("TaskStop", "KillShell", "KillBash"):
        tid = (call["input"] or {}).get("task_id") or (call["input"] or {}).get("shell_id")
        if tid in led.background and call["ok"]:
            led.background[tid]["status"] = "stopped"


def _claude_notification(led, text, ln):
    m = TASK_ID.search(text or "")
    if not m:
        return
    tid = m.group(1).strip()
    st = TASK_STATUS.search(text)
    status = st.group(1).strip() if st else "notified"
    if tid in led.background:
        if status in ("running",):
            return
        led.background[tid]["status"] = status
        led.background[tid]["done_line"] = ln


# --------------------------------------------------------------------------
# Codex transcript
# --------------------------------------------------------------------------

CODEX_INJECTED = ("# AGENTS.md", "<environment_context", "<user_instructions", "<permissions",
                  "<INSTRUCTIONS>", "<user_shell_command", "<turn_aborted", "<skill")


def _codex_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and "text" in x)
    return ""


def parse_codex(path: Path) -> Ledger:
    led = Ledger("codex", path)
    rows = []
    with open(path, errors="replace") as fh:
        for ln, raw in enumerate(fh, 1):
            try:
                rows.append((ln, json.loads(raw)))
            except ValueError:
                continue
    has_event_user = any(o.get("type") == "event_msg" and (o.get("payload") or {}).get("type") == "user_message" for _, o in rows)
    has_item_user = any(o.get("type") == "event_msg" and (o.get("payload") or {}).get("type") == "item_completed"
                        and ((o["payload"].get("item") or {}).get("type") == "UserMessage") for _, o in rows)
    pending: dict[str, dict] = {}
    for ln, o in rows:
        t = o.get("type")
        p = o.get("payload") or {}
        ts = o.get("timestamp")
        if t == "session_meta":
            led.session_id = p.get("id") or p.get("session_id")
            led.add_cwd(p.get("cwd"))
            continue
        if t == "turn_context":
            led.add_cwd(p.get("cwd"))
            continue
        if t == "compacted":
            led.compactions.append({"line": ln, "ts": ts, "text": short(str(p.get("message", "")), 600)})
            continue
        if t == "event_msg":
            pt = p.get("type")
            if pt == "user_message" and has_event_user:
                led.add_request(ln, ts, p.get("message", ""), "typed")
            elif pt == "item_completed" and not has_event_user and has_item_user:
                item = p.get("item") or {}
                if item.get("type") == "UserMessage":
                    led.add_request(ln, ts, _codex_text(item.get("content")), "typed")
            elif pt == "turn_aborted":
                led.interruptions.append({"line": ln, "ts": ts, "request": led.current_request()})
            continue
        if t != "response_item":
            continue
        pt = p.get("type")
        if pt == "message":
            text = _codex_text(p.get("content"))
            role = p.get("role")
            if role == "user" and not has_event_user and not has_item_user:
                if text.lstrip().startswith(CODEX_INJECTED):
                    continue
                led.add_request(ln, ts, text, "typed")
            elif role == "assistant" and text.strip():
                led.assistant.append({"line": ln, "ts": ts, "text": text, "request": led.current_request()})
            continue
        if pt in ("function_call", "custom_tool_call", "local_shell_call"):
            raw = p.get("arguments") if pt == "function_call" else p.get("input") if pt == "custom_tool_call" else p.get("action")
            if isinstance(raw, str):
                try:
                    inp = json.loads(raw)
                except ValueError:
                    inp = {"input": raw}
            else:
                inp = raw or {}
            text_in = raw if isinstance(raw, str) else json.dumps(raw or {})
            call = {"id": p.get("call_id") or p.get("id"), "name": p.get("name") or pt, "input": inp,
                    "line": ln, "ts": ts, "request": led.current_request(), "summary": short(_codex_cmd(inp, text_in), 160)}
            led.tools.append(call)
            pending[call["id"]] = call
            for f in PATCH_FILE.findall(text_in.replace("\\n", "\n")):
                f = f.strip()
                if f not in led.edited:
                    led.edited.append(f)
            continue
        if pt in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            call = pending.pop(p.get("call_id"), None)
            if not call:
                continue
            out = p.get("output")
            text = out if isinstance(out, str) else _codex_text(out) if isinstance(out, list) else json.dumps(out)
            call["result_line"] = ln
            codes = [int(c) for c in EXIT_CODE.findall(text)]
            code = codes[-1] if codes else 0
            call["ok"] = code == 0 and not re.search(r"\b(sandbox denied|rejected by user|aborted)\b", text[:500], re.I)
            call["error"] = "" if call["ok"] else short(text, 240)
            sess = re.search(r"Process running with session ID\s*(\d+)", text)
            if sess:
                led.background[sess.group(1)] = {"id": sess.group(1), "what": call["summary"], "line": call["line"],
                                                 "request": call["request"], "status": "running"}
            continue
    # a later write_stdin/poll that reports an exit for a session id closes it
    for c in led.tools:
        sid = str((c.get("input") or {}).get("session_id", ""))
        if sid in led.background and c.get("ok") is not None and "Process exited" in (c.get("error") or "") + json.dumps(c.get("input")):
            led.background[sid]["status"] = "exited"
    return led


def _codex_cmd(inp, text_in) -> str:
    if isinstance(inp, dict):
        for k in ("cmd", "command"):
            v = inp.get(k)
            if isinstance(v, list):
                return " ".join(map(str, v))
            if isinstance(v, str):
                return v
    m = re.search(r"cmd\s*:\s*[`'\"](.+?)[`'\"]\s*[,}]", text_in or "", re.S)
    return m.group(1) if m else (text_in or "")


# --------------------------------------------------------------------------
# live state
# --------------------------------------------------------------------------

def git(args, cwd, raw=False) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=20)
        return r.returncode, (r.stdout.rstrip("\n") if raw else r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def repo_root(path: str) -> str | None:
    p = Path(path).expanduser()
    d = p if p.is_dir() else p.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    code, out = git(["rev-parse", "--show-toplevel"], str(d))
    return out if code == 0 and out else None


def repo_state(root: str) -> dict:
    st = {"repo": root}
    _, porcelain = git(["status", "--porcelain"], root, raw=True)
    st["dirty"] = [l for l in porcelain.splitlines() if l.strip()]
    _, branch = git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    st["branch"] = branch
    code, upstream = git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], root)
    st["upstream"] = upstream if code == 0 else None
    _, remotes = git(["remote"], root)
    st["remotes"] = remotes.split()
    _, has_head = git(["rev-parse", "--verify", "-q", "HEAD"], root)
    st["has_commits"] = bool(has_head)
    if st["upstream"]:
        _, ahead = git(["rev-list", "--count", "@{u}..HEAD"], root)
        st["unpushed"] = int(ahead or 0)
    else:
        st["unpushed"] = None
    return st


def collect_repos(led: Ledger, extra: list[str]) -> list[dict]:
    roots = []
    candidates = list(led.edited) + list(extra)
    # commits made by shell commands count as touching that repo too
    for c in led.tools:
        cmd = c.get("summary", "")
        if re.search(r"\bgit\b.*\b(commit|add|push)\b", cmd):
            m = re.search(r"(?:cd|-C)\s+(\S+)", cmd)
            if m:
                candidates.append(os.path.expanduser(m.group(1).strip("'\";&")))
    for c in candidates:
        r = repo_root(c)
        if r and r not in roots:
            roots.append(r)
    return [repo_state(r) for r in roots]


# --------------------------------------------------------------------------
# digest
# --------------------------------------------------------------------------

def analyse(led: Ledger, extra_repos: list[str], check_git: bool = True) -> dict:
    led.mark_self_invocations()
    reqs = [r for r in led.requests if not r["self_invocation"]]
    later_text_by_req = {}
    for r in reqs:
        corpus = []
        for c in led.tools:
            if c["line"] > r["line"]:
                corpus.append(json.dumps(c.get("input"))[:4000])
        for a in led.assistant:
            if a["line"] > r["line"]:
                corpus.append(a["text"])
        later_text_by_req[r["n"]] = "\n".join(corpus)
    for r in reqs:
        toks = tokens_of(r["text"])
        r["named_things"] = sorted(toks)
        r["unmentioned_after"] = sorted(t for t in toks if t not in later_text_by_req[r["n"]])
        r["had_tool_work_after"] = any(c["line"] > r["line"] for c in led.tools)
        r["interrupted"] = any(i["request"] == r["n"] for i in led.interruptions)

    # promises: assistant sentences that announce future work
    promises = []
    for a in led.assistant:
        for s in sentences_with_promises(a["text"]):
            toks = tokens_of(s)
            later = "\n".join(json.dumps(c.get("input"))[:4000] for c in led.tools if c["line"] > a["line"])
            promises.append({"line": a["line"], "request": a["request"], "text": s,
                             "named_things": sorted(toks),
                             "unmentioned_after": sorted(t for t in toks if t not in later)})

    # failures: last outcome per distinct command matters, earlier failures that
    # were later rerun successfully are recorded but not blockers
    failures, tests = [], {}
    for c in led.tools:
        if c.get("ok") is False:
            failures.append({"line": c["line"], "request": c["request"], "tool": c["name"],
                             "what": c["summary"], "error": c.get("error", "")})
        cmd = c.get("summary", "")
        if c["name"] in ("Bash", "exec_command", "shell", "exec", "local_shell_call", "function_call") and TEST_CMD.search(cmd):
            key = re.sub(r"\s+", " ", cmd)
            tests[key] = {"command": key, "line": c["line"], "request": c["request"],
                          "ok": c.get("ok"), "error": c.get("error", "")}

    background = [b for b in led.background.values() if b["status"] in ("running",)]
    repos = collect_repos(led, extra_repos) if check_git else []

    final = led.assistant[-1] if led.assistant else None
    blockers = []

    def add(kind, text, where):
        blockers.append({"n": len(blockers) + 1, "kind": kind, "text": text, "where": where})

    for t in tests.values():
        if t["ok"] is False:
            add("failing-test", f"last run of `{short(t['command'], 100)}` failed: {short(t['error'], 140)}",
                f"request #{t['request']}, transcript line {t['line']}")
    for b in background:
        add("background", f"background task {b['id']} ({short(b['what'], 100)}) started, no completion seen",
            f"request #{b['request']}, transcript line {b['line']}")
    for r in repos:
        if r["dirty"]:
            add("uncommitted", f"{r['repo']}: {len(r['dirty'])} uncommitted change(s): "
                + ", ".join(x[3:] for x in r["dirty"][:6]) + (" …" if len(r["dirty"]) > 6 else ""), "live git status")
        if r["unpushed"]:
            add("unpushed", f"{r['repo']}: {r['unpushed']} commit(s) not pushed to {r['upstream']}", "live git status")
        if r["has_commits"] and r["upstream"] is None and r["remotes"]:
            add("no-upstream", f"{r['repo']}: branch {r['branch']} has no upstream; push state unknown", "live git status")
    for r in reqs:
        if r["interrupted"] and not any(x["line"] > r["line"] for x in reqs):
            add("interrupted", f"the last request was interrupted: \"{short(r['text'], 120)}\"",
                f"request #{r['n']}, transcript line {r['line']}")
    for r in reqs:
        files = [t for t in r["named_things"] if FILE_LIKE.search(t)]
        if files and IMPERATIVE.search(r["text"]):
            tool_corpus = "\n".join(json.dumps(c.get("input"))[:4000] for c in led.tools if c["line"] > r["line"])
            untouched = [f for f in files if f not in tool_corpus]
            if untouched:
                add("possible-dropped-request", f"request #{r['n']} names {', '.join(untouched[:4])}, "
                    f"which no later tool call touched: \"{short(r['text'], 120)}\"",
                    f"request #{r['n']}, transcript line {r['line']}")
    flagged = set()
    for p in promises:
        files = [t for t in p["unmentioned_after"] if FILE_LIKE.search(t) and t not in flagged]
        if files and re.search(r"\b(I['’]ll|I will|next|then|after|still need|TODO|remaining)\b", p["text"], re.I):
            flagged.update(files)
            add("possible-unkept-promise", f"the agent said \"{p['text']}\" but no later tool call touched "
                + ", ".join(files[:4]), f"request #{p['request']}, transcript line {p['line']}")
    if final and QUESTION_END.search(final["text"].strip()):
        add("open-question", f"the agent's last message ends with a question: \"{short(final['text'][-200:], 160)}\"",
            f"transcript line {final['line']}")

    return {
        "tool": "are-we-done-here", "version": VERSION, "runtime": led.runtime,
        "transcript": led.path, "session_id": led.session_id, "cwds": led.cwds,
        "compactions": led.compactions,
        "requests": [{k: r[k] for k in ("n", "line", "ts", "source", "text", "named_things",
                                        "unmentioned_after", "had_tool_work_after", "interrupted")} for r in reqs],
        "promises": promises, "failures": failures, "tests": list(tests.values()),
        "background_open": background, "edited_files": led.edited, "repos": repos,
        "final_assistant_message": short(final["text"], 600) if final else None,
        "mechanical_blockers": blockers,
    }


def render_markdown(d: dict) -> str:
    out = [f"# are-we-done-here digest ({d['runtime']})", "",
           f"transcript: {d['transcript']}", f"session: {d['session_id']}", ""]
    if d["compactions"]:
        out += ["## Compacted context (earlier turns summarised by the host)"]
        out += [f"- line {c['line']}: {c['text']}" for c in d["compactions"]] + [""]
    out += [f"## User requests ({len(d['requests'])})"]
    for r in d["requests"]:
        flags = []
        if r["interrupted"]:
            flags.append("INTERRUPTED")
        if not r["had_tool_work_after"]:
            flags.append("no tool work after it")
        if r["unmentioned_after"]:
            flags.append("never mentioned again: " + ", ".join(r["unmentioned_after"][:6]))
        out.append(f"{r['n']}. [line {r['line']}, {r['source']}] {short(r['text'], 400)}"
                   + (f"\n   flags: {'; '.join(flags)}" if flags else ""))
    out += ["", f"## Agent promises and future-tense statements ({len(d['promises'])})"]
    for p in d["promises"][-40:]:
        extra = f"  (never acted on: {', '.join(p['unmentioned_after'])})" if p["unmentioned_after"] else ""
        out.append(f"- [line {p['line']}, req #{p['request']}] {p['text']}{extra}")
    out += ["", f"## Failed tool calls ({len(d['failures'])})"]
    for f in d["failures"][-30:]:
        out.append(f"- [line {f['line']}, req #{f['request']}] {f['tool']}: {f['what']} -> {f['error']}")
    out += ["", "## Test commands (last outcome each)"]
    for t in d["tests"]:
        state = "passed" if t["ok"] else "FAILED" if t["ok"] is False else "unknown"
        out.append(f"- [line {t['line']}, req #{t['request']}] {state}: {short(t['command'], 160)}")
    out += ["", "## Background work without a completion notice"]
    out += [f"- {b['id']}: {b['what']} (line {b['line']})" for b in d["background_open"]] or ["- none"]
    out += ["", "## Repos touched (live git state)"]
    for r in d["repos"]:
        up = r["upstream"] or "no upstream"
        out.append(f"- {r['repo']} [{r['branch']} -> {up}] dirty={len(r['dirty'])} unpushed={r['unpushed']}")
    if not d["repos"]:
        out.append("- none detected")
    out += ["", "## Agent's last message", d["final_assistant_message"] or "(none)", "",
            f"## Mechanical blockers ({len(d['mechanical_blockers'])})"]
    out += [f"{b['n']}. [{b['kind']}] {b['text']} ({b['where']})" for b in d["mechanical_blockers"]] or ["none"]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# close
# --------------------------------------------------------------------------

def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    d = base / "are-we-done-here"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(msg: str):
    try:
        with open(state_dir() / "close.log", "a") as fh:
            fh.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + msg + "\n")
    except OSError:
        pass


TTY_RESTORE = (
    "\x1b[<u"        # pop kitty keyboard protocol
    "\x1b[?2004l"    # bracketed paste off
    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l"  # mouse reporting off
    "\x1b[?1049l"    # leave alternate screen
    "\x1b[?25h"      # show cursor
)


def restore_tty(tty: str):
    if not tty or tty in ("??", "-") or not re.fullmatch(r"ttys?\d+|pts/\d+", tty):
        return
    dev = "/dev/" + tty
    try:
        with open(dev, "w") as fh:
            fh.write(TTY_RESTORE)
        subprocess.run(["stty", "sane"], stdin=open(dev), timeout=5)
    except OSError:
        pass


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def closer(pid: int, lstart: str, comm: str, kind: str, tty: str, delay: float):
    """Runs detached. Re-verifies identity, sends SIGTERM once, never SIGKILL."""
    time.sleep(max(0.0, delay))
    info = ps_info(pid)
    if not info or info["lstart"] != lstart or info["comm"] != comm:
        log(f"skip pid={pid}: process changed or gone before close")
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        log(f"SIGTERM pid={pid} failed: {e}")
        return
    log(f"SIGTERM sent to {kind} pid={pid} ({comm})")
    for _ in range(100):
        if not alive(pid):
            break
        time.sleep(0.1)
    if alive(pid):
        log(f"pid={pid} still alive 10s after SIGTERM; left running (no SIGKILL)")
        return
    if kind == "codex":
        restore_tty(tty)
    log(f"pid={pid} exited")


def cmd_close(a) -> int:
    plan = resolve_target()
    t = plan["target"]
    if t and a.expect_pid is not None and t["pid"] != a.expect_pid:
        plan["refusals"].append(f"resolved pid {t['pid']} is not the expected pid {a.expect_pid}")
    view = {
        "action": "close", "dry_run": bool(a.dry_run), "delay_s": a.delay,
        "target": None if not t else {k: t[k] for k in ("pid", "kind", "comm", "tty", "lstart")},
        "signal": "SIGTERM", "refusals": plan["refusals"], "ancestors": plan["chain"],
    }
    if t and not plan["refusals"]:
        try:
            os.kill(t["pid"], 0)  # permission probe only; signal 0 delivers nothing
        except PermissionError:
            plan["refusals"].append("not permitted to signal the session process (sandbox?); "
                                    "rerun close with the host's escalation, or ask the user to exit")
        except ProcessLookupError:
            plan["refusals"].append("session process vanished")
    if plan["refusals"]:
        view["result"] = "refused"
        print(json.dumps(view, indent=2))
        return 2
    if a.dry_run:
        view["result"] = "dry-run: nothing signalled"
        print(json.dumps(view, indent=2))
        return 0
    # detach: new session so the host's tool runner can return and render the
    # final message before the signal arrives
    pid = os.fork()
    if pid == 0:
        os.setsid()
        if os.fork() != 0:
            os._exit(0)
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        try:
            closer(t["pid"], t["lstart"], t["comm"], t["kind"], t["tty"], a.delay)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)
    view["result"] = f"scheduled: SIGTERM to {t['kind']} pid {t['pid']} in {a.delay}s"
    print(json.dumps(view, indent=2))
    return 0


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------

def load(a) -> Ledger:
    cwd = os.getcwd()
    if a.transcript:
        path = Path(a.transcript).expanduser()
        kind = a.runtime or _sniff(path)
    else:
        kind, path = find_transcript(a.runtime or runtime(), cwd)
        if not path:
            raise SystemExit("are-we-done-here: could not find this session's transcript; pass --transcript")
    return parse_codex(path) if kind == "codex" else parse_claude(path)


def _sniff(path: Path) -> str:
    with open(path, errors="replace") as fh:
        for _ in range(5):
            line = fh.readline()
            if '"session_meta"' in line or '"response_item"' in line:
                return "codex"
    return "claude"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="awdh", description=__doc__.splitlines()[0])
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="print this session's transcript path")
    f.add_argument("--runtime", choices=["claude", "codex"])

    d = sub.add_parser("digest", help="evidence ledger for the whole session")
    d.add_argument("--transcript")
    d.add_argument("--runtime", choices=["claude", "codex"])
    d.add_argument("--json", action="store_true")
    d.add_argument("--repo", action="append", default=[], help="extra repo path to check")
    d.add_argument("--no-git", action="store_true", help="skip live git checks")

    c = sub.add_parser("close", help="end this session's own CLI process")
    c.add_argument("--dry-run", action="store_true")
    c.add_argument("--delay", type=float, default=3.0)
    c.add_argument("--expect-pid", type=int, help="refuse unless the resolved target is this pid")

    a = ap.parse_args(argv)
    if a.cmd == "find":
        kind, path = find_transcript(a.runtime or runtime(), os.getcwd())
        if not path:
            print("not found", file=sys.stderr)
            return 1
        print(json.dumps({"runtime": kind, "transcript": str(path)}))
        return 0
    if a.cmd == "digest":
        led = load(a)
        res = analyse(led, a.repo, check_git=not a.no_git)
        print(json.dumps(res, indent=2) if a.json else render_markdown(res))
        return BLOCKER_EXIT if res["mechanical_blockers"] else 0
    if a.cmd == "close":
        return cmd_close(a)
    return 1


if __name__ == "__main__":
    sys.exit(main())
