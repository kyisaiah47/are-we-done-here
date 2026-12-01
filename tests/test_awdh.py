#!/usr/bin/env python3
"""Tests for are-we-done-here.

Run: python3 -m unittest discover -s tests -v

The close tests only ever signal a disposable dummy process that this file
compiles and starts itself (tests/dummy_cli.c). Every close call passes
--expect-pid with the dummy's pid and sets CLAUDE_PID to it, so even a
resolution bug cannot reach a real Claude Code or Codex session.
"""
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "are-we-done-here" / "scripts" / "awdh.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLANG = shutil.which("clang", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin") or shutil.which("gcc")

spec = importlib.util.spec_from_file_location("awdh", SCRIPT)
awdh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(awdh)


def sh(cmd, cwd):
    subprocess.run(cmd, cwd=cwd, shell=True, check=True, capture_output=True)


def make_repo(tmp: Path, files, state: str) -> Path:
    """Create a repo with a bare remote. state: clean | dirty | unpushed."""
    remote = tmp / "remote.git"
    repo = tmp / "repo"
    sh(f"git init -q --bare -b main {remote}", tmp)
    sh(f"git init -q -b main {repo}", tmp)
    sh("git config user.email t@example.com && git config user.name Test && git config commit.gpgsign false", repo)
    for f in files:
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("seed\n")
    sh("git add -A && git commit -qm init", repo)
    sh(f"git remote add origin {remote} && git push -qu origin main", repo)
    if state == "dirty":
        (repo / files[0]).write_text("changed\n")
    elif state == "unpushed":
        (repo / files[0]).write_text("changed\n")
        sh("git commit -qam change", repo)
    return repo


def digest(fixture: str, repo: Path, tmp: Path, runtime=None) -> dict:
    text = (FIXTURES / fixture).read_text().replace("{{REPO}}", str(repo))
    path = tmp / fixture
    path.write_text(text)
    args = [sys.executable, str(SCRIPT), "digest", "--json", "--transcript", str(path)]
    if runtime:
        args += ["--runtime", runtime]
    r = subprocess.run(args, capture_output=True, text=True, cwd=tmp)
    assert r.returncode in (0, 3), r.stderr
    d = json.loads(r.stdout)
    d["_exit"] = r.returncode
    return d


def kinds(d):
    return sorted({b["kind"] for b in d["mechanical_blockers"]})


class DigestFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="awdh-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_done_session_has_no_blockers(self):
        repo = make_repo(self.tmp, ["cli.py"], "clean")
        d = digest("claude_done.jsonl", repo, self.tmp)
        self.assertEqual(kinds(d), [])
        self.assertEqual(d["_exit"], 0)
        self.assertEqual(len(d["requests"]), 1, "the closing 'are we done here?' must not count as a request")
        self.assertEqual(d["repos"][0]["unpushed"], 0)

    def test_unfinished_session(self):
        repo = make_repo(self.tmp, ["parse.py"], "dirty")
        d = digest("claude_unfinished.jsonl", repo, self.tmp)
        self.assertEqual(d["_exit"], 3)
        for k in ("failing-test", "background", "uncommitted"):
            self.assertIn(k, kinds(d))
        bg = [b for b in d["mechanical_blockers"] if b["kind"] == "background"][0]
        self.assertIn("bg7fix01", bg["text"])
        self.assertIn("transcript line", bg["where"])
        self.assertTrue(any("test_leap_year" in p["text"] for p in d["promises"]))

    def test_last_task_done_but_earlier_request_dropped(self):
        repo = make_repo(self.tmp, ["config.py", "README.md", "CHANGELOG.md"], "clean")
        d = digest("claude_dropped.jsonl", repo, self.tmp)
        self.assertEqual(d["_exit"], 3)
        self.assertIn("possible-dropped-request", kinds(d))
        self.assertIn("possible-unkept-promise", kinds(d))
        dropped = [b for b in d["mechanical_blockers"] if b["kind"] == "possible-dropped-request"]
        self.assertTrue(all("CHANGELOG.md" in b["text"] for b in dropped))
        self.assertIn("request #1", dropped[0]["where"])
        self.assertEqual(len(d["requests"]), 2, "queued message counts as a request")
        self.assertNotIn("uncommitted", kinds(d))

    def test_uncommitted_work(self):
        repo = make_repo(self.tmp, ["api.py"], "dirty")
        d = digest("claude_uncommitted.jsonl", repo, self.tmp)
        self.assertEqual(kinds(d), ["uncommitted"])
        self.assertIn("api.py", d["mechanical_blockers"][0]["text"])
        self.assertEqual(d["background_open"], [], "a notified background task is finished")

    def test_unpushed_commit(self):
        repo = make_repo(self.tmp, ["api.py"], "unpushed")
        d = digest("claude_uncommitted.jsonl", repo, self.tmp)
        self.assertEqual(kinds(d), ["unpushed"])

    def test_phrase_in_earlier_request_is_a_real_request(self):
        repo = make_repo(self.tmp, ["x.py"], "clean")
        d = digest("claude_mentions_phrase.jsonl", repo, self.tmp)
        self.assertEqual(len(d["requests"]), 1)
        self.assertIn("are_we_done_here.py", d["requests"][0]["text"])
        self.assertIn("interrupted", kinds(d))
        self.assertIn("possible-dropped-request", kinds(d))

    def test_codex_done(self):
        repo = make_repo(self.tmp, ["pyproject.toml"], "clean")
        d = digest("codex_done.jsonl", repo, self.tmp)
        self.assertEqual(d["runtime"], "codex")
        self.assertEqual(kinds(d), [])
        self.assertEqual(len(d["requests"]), 1, "injected environment_context is not a request")

    def test_codex_unfinished(self):
        repo = make_repo(self.tmp, ["retry.py"], "dirty")
        d = digest("codex_unfinished.jsonl", repo, self.tmp)
        for k in ("failing-test", "open-question", "uncommitted"):
            self.assertIn(k, kinds(d))

    def test_markdown_render(self):
        repo = make_repo(self.tmp, ["parse.py"], "dirty")
        text = (FIXTURES / "claude_unfinished.jsonl").read_text().replace("{{REPO}}", str(repo))
        p = self.tmp / "t.jsonl"
        p.write_text(text)
        r = subprocess.run([sys.executable, str(SCRIPT), "digest", "--transcript", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)
        self.assertIn("## Mechanical blockers", r.stdout)
        self.assertIn("1. [line", r.stdout)


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="awdh-find-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_find(self, env, runtime):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        e.update(env)
        r = subprocess.run([sys.executable, str(SCRIPT), "find", "--runtime", runtime],
                           capture_output=True, text=True, env=e, cwd=self.tmp)
        return r

    def test_claude_by_session_id(self):
        sid = "11111111-2222-4333-8444-555555555555"
        proj = self.tmp / "cfg" / "projects" / "-some-project"
        proj.mkdir(parents=True)
        (proj / f"{sid}.jsonl").write_text("{}\n")
        (proj / "other.jsonl").write_text("{}\n")
        r = self.run_find({"CLAUDE_CONFIG_DIR": str(self.tmp / "cfg"), "CLAUDE_CODE_SESSION_ID": sid}, "claude")
        self.assertEqual(json.loads(r.stdout)["transcript"], str(proj / f"{sid}.jsonl"))

    def test_claude_falls_back_to_cwd_slug(self):
        cwd = str(self.tmp.resolve())
        proj = self.tmp / "cfg" / "projects" / awdh.cwd_slug(cwd)
        proj.mkdir(parents=True)
        (proj / "a.jsonl").write_text("{}\n")
        time.sleep(0.01)
        (proj / "b.jsonl").write_text("{}\n")
        e = {"CLAUDE_CONFIG_DIR": str(self.tmp / "cfg"), "CLAUDE_CODE_SESSION_ID": "not-a-real-session"}
        ee = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        ee.update(e)
        r = subprocess.run([sys.executable, str(SCRIPT), "find", "--runtime", "claude"],
                           capture_output=True, text=True, env=ee, cwd=cwd)
        self.assertEqual(json.loads(r.stdout)["transcript"], str(proj / "b.jsonl"))

    def test_codex_by_thread_id(self):
        tid = "01aaaaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
        day = self.tmp / "codex" / "sessions" / "2026" / "11" / "01"
        day.mkdir(parents=True)
        f = day / f"rollout-2026-11-01T10-00-00-{tid}.jsonl"
        f.write_text('{"type":"session_meta","payload":{"id":"%s","cwd":"/x"}}\n' % tid)
        r = self.run_find({"CODEX_HOME": str(self.tmp / "codex"), "CODEX_THREAD_ID": tid}, "codex")
        self.assertEqual(json.loads(r.stdout)["transcript"], str(f))


@unittest.skipUnless(CLANG, "needs a C compiler for the dummy CLI process")
class CloseAgainstDummy(unittest.TestCase):
    """Only ever signals a dummy process started here."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="awdh-close-"))
        (cls.tmp / "bin").mkdir()
        for name in ("claude", "codex"):
            subprocess.run([CLANG, "-O2", "-o", str(cls.tmp / "bin" / name),
                            str(Path(__file__).parent / "dummy_cli.c")], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.procs = []
        self.state = Path(tempfile.mkdtemp(prefix="awdh-state-"))

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()  # Popen.kill targets exactly the dummy it started
                p.wait()
        shutil.rmtree(self.state, ignore_errors=True)

    def start(self, name, close_args, env_extra=None, expect="$PPID"):
        out = self.tmp / f"out-{name}-{len(self.procs)}-{time.time_ns()}.json"
        inner = (f'export CLAUDE_PID="$PPID"; '
                 f'"{sys.executable}" "{SCRIPT}" close --expect-pid {expect} {close_args} > "{out}" 2>&1; '
                 f'echo "$?" > "{out}.rc"')
        env = {k: v for k, v in os.environ.items() if not k.startswith("CODEX")}
        env["XDG_STATE_HOME"] = str(self.state)
        env.update(env_extra or {})
        p = subprocess.Popen([str(self.tmp / "bin" / name), "/bin/sh", "-c", inner], env=env)
        self.procs.append(p)
        for _ in range(200):
            if Path(f"{out}.rc").exists():
                break
            time.sleep(0.05)
        rc = int(Path(f"{out}.rc").read_text().strip())
        return p, rc, json.loads(out.read_text())

    def wait_exit(self, p, seconds=10):
        try:
            return p.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return None

    def test_dry_run_resolves_dummy_and_signals_nothing(self):
        p, rc, view = self.start("claude", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual(view["target"]["pid"], p.pid)
        self.assertEqual(view["target"]["kind"], "claude")
        self.assertIn("dry-run", view["result"])
        self.assertIsNone(self.wait_exit(p, 1.5), "dry run must leave the process running")

    def test_close_claude_dummy_with_sigterm(self):
        p, rc, view = self.start("claude", "--delay 0.5")
        self.assertEqual(rc, 0, view)
        self.assertEqual(view["target"]["pid"], p.pid)
        self.assertIsNone(self.wait_exit(p, 0.2), "close waits for the delay before signalling")
        self.assertEqual(self.wait_exit(p, 10), -signal.SIGTERM)
        log = (self.state / "are-we-done-here" / "close.log").read_text()
        self.assertIn(f"SIGTERM sent to claude pid={p.pid}", log)

    def test_close_codex_dummy_with_sigterm(self):
        p, rc, view = self.start("codex", "--delay 0.3", {"CODEX_THREAD_ID": "fixture-thread"})
        self.assertEqual(rc, 0, view)
        self.assertEqual(view["target"]["kind"], "codex")
        self.assertEqual(self.wait_exit(p, 10), -signal.SIGTERM)

    def test_refuses_when_expected_pid_differs(self):
        p, rc, view = self.start("claude", "--delay 0.1", expect="999999")
        self.assertEqual(rc, 2)
        self.assertEqual(view["result"], "refused")
        self.assertIsNone(self.wait_exit(p, 1.5))

    def test_refuses_codex_without_thread_env(self):
        p, rc, view = self.start("codex", "--delay 0.1")
        self.assertEqual(rc, 2)
        self.assertTrue(any("CODEX_THREAD_ID" in r for r in view["refusals"]))
        self.assertIsNone(self.wait_exit(p, 1.5))

    def test_refuses_when_claude_pid_env_disagrees(self):
        out = self.tmp / "mismatch.json"
        inner = (f'export CLAUDE_PID=1; "{sys.executable}" "{SCRIPT}" close --expect-pid "$PPID" --delay 0.1 > "{out}"; '
                 f'echo $? > "{out}.rc"')
        env = dict(os.environ, XDG_STATE_HOME=str(self.state))
        p = subprocess.Popen([str(self.tmp / "bin" / "claude"), "/bin/sh", "-c", inner], env=env)
        self.procs.append(p)
        for _ in range(200):
            if Path(f"{out}.rc").exists():
                break
            time.sleep(0.05)
        self.assertEqual(Path(f"{out}.rc").read_text().strip(), "2")
        self.assertTrue(any("disagrees" in r for r in json.loads(out.read_text())["refusals"]))
        self.assertIsNone(self.wait_exit(p, 1.0))

    def test_closer_skips_a_replaced_process(self):
        p = subprocess.Popen([str(self.tmp / "bin" / "claude")])
        self.procs.append(p)
        time.sleep(0.2)
        info = awdh.ps_info(p.pid)
        os.environ["XDG_STATE_HOME"] = str(self.state)
        try:
            awdh.closer(p.pid, "Thu Jan  1 00:00:00 1970", info["comm"], "claude", "", 0)
        finally:
            os.environ.pop("XDG_STATE_HOME", None)
        self.assertIsNone(self.wait_exit(p, 0.5), "a start-time mismatch must not be signalled")


class Classification(unittest.TestCase):
    def test_cli_kind(self):
        k = awdh.cli_kind
        self.assertEqual(k({"comm": "/Users/x/.local/share/claude/versions/2.1.0", "args": ""}), "claude")
        self.assertEqual(k({"comm": "/opt/homebrew/bin/claude", "args": ""}), "claude")
        self.assertEqual(k({"comm": "node", "args": "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"}), "claude")
        self.assertEqual(k({"comm": "/x/vendor/bin/codex", "args": ""}), "codex")
        for comm in ("-zsh", "/bin/zsh", "login", "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal",
                     "tmux", "node", "/usr/bin/python3"):
            self.assertIsNone(k({"comm": comm, "args": "claude --resume"}), comm)


if __name__ == "__main__":
    unittest.main()


class QueuedImageMessage(unittest.TestCase):
    """A message queued mid-turn with an image attached arrives as a list of content blocks (2026-12-01)."""

    def test_list_prompt_is_read_as_text(self):
        tmp = Path(tempfile.mkdtemp(prefix="awdh-img-"))
        try:
            rows = [
                {"type": "user", "timestamp": "2026-12-01T00:00:00Z", "cwd": str(tmp),
                 "message": {"role": "user", "content": "rename load_config"}},
                {"type": "attachment", "timestamp": "2026-12-01T00:01:00Z", "cwd": str(tmp),
                 "attachment": {"type": "queued_command", "origin": {"kind": "human"},
                                "prompt": [{"type": "text", "text": "also fix this banner"},
                                           {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]}},
            ]
            path = tmp / "t.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            r = subprocess.run([sys.executable, str(SCRIPT), "digest", "--json", "--transcript", str(path)],
                               capture_output=True, text=True, cwd=tmp)
            self.assertIn(r.returncode, (0, 3), r.stderr)
            reqs = [q["text"] for q in json.loads(r.stdout)["requests"]]
            self.assertIn("also fix this banner", reqs)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
