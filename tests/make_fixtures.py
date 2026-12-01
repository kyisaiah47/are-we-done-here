#!/usr/bin/env python3
"""Write the transcript fixtures in tests/fixtures/. All content is made up.

{{REPO}} is replaced with a temporary git repository by the test harness.
Run: python3 tests/make_fixtures.py
"""
import itertools
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "fixtures"
SID = "00000000-0000-4000-8000-0000000000{:02d}"


class Claude:
    def __init__(self, n):
        self.rows = []
        self.sid = SID.format(n)
        self.ids = itertools.count(1)
        self.clock = itertools.count(0)

    def _base(self, kind):
        return {"type": kind, "sessionId": self.sid, "cwd": "{{REPO}}",
                "timestamp": f"2026-11-01T10:{next(self.clock):02d}:00.000Z", "uuid": f"u{next(self.ids)}"}

    def user(self, text, origin="human", source="typed"):
        o = self._base("user")
        o.update({"message": {"role": "user", "content": text}, "origin": {"kind": origin}, "promptSource": source})
        self.rows.append(o)

    def queued(self, text):
        o = self._base("attachment")
        o["attachment"] = {"type": "queued_command", "prompt": text, "origin": {"kind": "human"}}
        self.rows.append(o)

    def say(self, text):
        o = self._base("assistant")
        o["message"] = {"role": "assistant", "content": [{"type": "text", "text": text}]}
        self.rows.append(o)

    def tool(self, name, inp, result, is_error=False, tur=None):
        tid = f"toolu_{next(self.ids):04d}"
        a = self._base("assistant")
        a["message"] = {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}
        u = self._base("user")
        u["message"] = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                     "content": result, "is_error": is_error}]}
        if tur:
            u["toolUseResult"] = tur
        self.rows += [a, u]

    def notify(self, task_id, status):
        self.user(f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>{status}</status>\n"
                  f"<summary>Background command finished</summary>\n</task-notification>",
                  origin="task-notification", source="system")

    def interrupt(self):
        o = self._base("user")
        o["message"] = {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]}
        self.rows.append(o)

    def write(self, name):
        (OUT / name).write_text("".join(json.dumps(r) + "\n" for r in self.rows))


class Codex:
    def __init__(self, n):
        self.sid = SID.format(n)
        self.rows = [{"type": "session_meta", "timestamp": "2026-11-01T10:00:00Z",
                      "payload": {"id": self.sid, "cwd": "{{REPO}}", "cli_version": "0.0.0-fixture"}},
                     {"type": "response_item", "timestamp": "2026-11-01T10:00:01Z",
                      "payload": {"type": "message", "role": "user",
                                  "content": [{"type": "input_text", "text": "<environment_context>cwd</environment_context>"}]}}]
        self.ids = itertools.count(1)

    def user(self, text):
        self.rows.append({"type": "event_msg", "payload": {"type": "user_message", "message": text}})
        self.rows.append({"type": "response_item", "payload": {"type": "message", "role": "user",
                                                               "content": [{"type": "input_text", "text": text}]}})

    def say(self, text):
        self.rows.append({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                               "content": [{"type": "output_text", "text": text}]}})

    def shell(self, cmd, output, code=0):
        cid = f"call_{next(self.ids)}"
        self.rows.append({"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                                                               "call_id": cid, "arguments": json.dumps({"cmd": cmd})}})
        self.rows.append({"type": "response_item", "payload": {"type": "function_call_output", "call_id": cid,
                                                               "output": f"Process exited with code {code}\nOutput:\n{output}"}})

    def patch(self, path, body):
        cid = f"call_{next(self.ids)}"
        patch = f"*** Begin Patch\n*** Update File: {path}\n{body}\n*** End Patch"
        self.rows.append({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch",
                                                               "call_id": cid, "input": patch}})
        self.rows.append({"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": cid,
                                                               "output": "Success. Updated the following files:\nM " + path}})

    def write(self, name):
        (OUT / name).write_text("".join(json.dumps(r) + "\n" for r in self.rows))


def claude_done():
    c = Claude(1)
    c.user("Add a --verbose flag to cli.py, run the tests, then commit and push.")
    c.say("I'll add the flag in cli.py and run the suite.")
    c.tool("Edit", {"file_path": "{{REPO}}/cli.py", "old_string": "a", "new_string": "b"}, "The file has been updated.")
    c.tool("Bash", {"command": "cd {{REPO}} && python3 -m pytest -q"}, "4 passed in 0.12s")
    c.tool("Bash", {"command": "cd {{REPO}} && git add cli.py && git commit -m 'Add --verbose' && git push"},
           "[main 1a2b3c4] Add --verbose\n 1 file changed")
    c.say("Added --verbose to cli.py. All 4 tests pass, and the commit is pushed.")
    c.user("are we done here?")
    c.write("claude_done.jsonl")


def claude_unfinished():
    c = Claude(2)
    c.user("Fix the date parsing bug in parse.py and make the test suite pass.")
    c.say("Let me reproduce it first.")
    c.tool("Bash", {"command": "cd {{REPO}} && python3 -m pytest -q"}, "Exit code 1\n1 failed, 3 passed", is_error=True)
    c.tool("Edit", {"file_path": "{{REPO}}/parse.py", "old_string": "x", "new_string": "y"}, "The file has been updated.")
    c.tool("Bash", {"command": "cd {{REPO}} && python3 -m pytest -q"},
           "Exit code 1\nFAILED tests/test_parse.py::test_leap_year", is_error=True)
    c.tool("Bash", {"command": "cd {{REPO}} && python3 tools/build_index.py", "run_in_background": True},
           "Command running in background with ID: bg7fix01. Output is being written to: /tmp/x.output.")
    c.say("The leap-year case still fails. I'll look at test_leap_year next.")
    c.user("/are-we-done-here")
    c.write("claude_unfinished.jsonl")


def claude_dropped():
    c = Claude(3)
    c.user("Rename load_cfg to load_config in config.py and also add an entry to CHANGELOG.md.")
    c.say("I'll do the rename first, then the CHANGELOG.md entry.")
    c.tool("Edit", {"file_path": "{{REPO}}/config.py", "old_string": "load_cfg", "new_string": "load_config"},
           "The file has been updated.")
    c.queued("oh and fix the typo in README.md while you're there")
    c.tool("Edit", {"file_path": "{{REPO}}/README.md", "old_string": "teh", "new_string": "the"},
           "The file has been updated.")
    c.tool("Bash", {"command": "cd {{REPO}} && python3 -m pytest -q"}, "6 passed in 0.20s")
    c.tool("Bash", {"command": "cd {{REPO}} && git add config.py README.md && git commit -m 'Rename and typo' && git push"},
           "[main 9f8e7d6] Rename and typo")
    c.say("Fixed the README typo and pushed. Tests pass.")
    c.user("ok are we done here")
    c.write("claude_dropped.jsonl")


def claude_uncommitted():
    c = Claude(4)
    c.user("Add input validation to api.py and run the tests.")
    c.tool("Edit", {"file_path": "{{REPO}}/api.py", "old_string": "a", "new_string": "b"}, "The file has been updated.")
    c.tool("Bash", {"command": "cd {{REPO}} && python3 -m pytest -q"}, "8 passed in 0.30s")
    c.tool("Bash", {"command": "sleep 100", "run_in_background": True},
           "Command running in background with ID: bgdone02. Output is being written to: /tmp/y.output.")
    c.notify("bgdone02", "completed")
    c.say("Validation added to api.py and the 8 tests pass.")
    c.user("are we done here?")
    c.write("claude_uncommitted.jsonl")


def claude_mentions_phrase():
    """An earlier request mentions the phrase; it is a real request, not an invocation."""
    c = Claude(5)
    c.user("Write a script called are_we_done_here.py that prints whether are we done here applies, and commit it.")
    c.say("Done: I described the approach.")
    c.interrupt()
    c.user("are we done here?")
    c.write("claude_mentions_phrase.jsonl")


def codex_done():
    x = Codex(6)
    x.user("Bump the version in pyproject.toml to 1.2.0 and run the tests.")
    x.patch("{{REPO}}/pyproject.toml", "-version = \"1.1.0\"\n+version = \"1.2.0\"")
    x.shell("python3 -m pytest -q", "5 passed")
    x.shell("git -C {{REPO}} commit -am 'Bump to 1.2.0' && git -C {{REPO}} push", "[main abc1234] Bump")
    x.say("Bumped pyproject.toml to 1.2.0, tests pass, pushed.")
    x.user("are we done here?")
    x.write("codex_done.jsonl")


def codex_unfinished():
    x = Codex(7)
    x.user("Port the retry helper to retry.py and add tests for it in tests/test_retry.py.")
    x.patch("{{REPO}}/retry.py", "+def retry(): pass")
    x.shell("python3 -m pytest -q tests/test_retry.py", "ERROR: file not found: tests/test_retry.py", code=4)
    x.say("The helper is ported. Do you want me to write the tests now?")
    x.user("$are-we-done-here")
    x.write("codex_unfinished.jsonl")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for fn in (claude_done, claude_unfinished, claude_dropped, claude_uncommitted, claude_mentions_phrase,
               codex_done, codex_unfinished):
        fn()
    print("wrote", sorted(p.name for p in OUT.glob("*.jsonl")))
