---
name: are-we-done-here
description: Audit the whole current session for anything left undone (every user request, agent promise, failed test, uncommitted or unpushed change, background job, open question), check the live state, then either close this session in one line or list exactly what is left. Use only when the user asks "are we done here?", "anything left?", "can I close this?", or invokes this skill. Never invoke it on your own at the end of a task.
---

# Are We Done Here?

Answer the question the user would get from a careful colleague at the end of a session: is every single thing they asked for in this session delivered and verified? If yes, say so in one line and close this session. If no, list what is left and stay open.

This skill audits and closes. It does not do the remaining work. If the user wants the work finished, that is a separate request (the sibling skill dont-stop-working carries work to completion; this one checks the result and ends the session).

## 1. Collect the evidence

Resolve `scripts/awdh.py` inside this skill's own directory, then run:

```bash
python3 <skill-dir>/scripts/awdh.py digest
```

It finds this session's transcript (Claude Code: `$CLAUDE_CODE_SESSION_ID` under `<config>/projects/`; Codex: `$CODEX_THREAD_ID` under `$CODEX_HOME/sessions/`), reads all of it, and prints:

- every user request in order, numbered, with its transcript line, including messages queued mid-turn and slash commands;
- agent promises and future-tense statements ("I'll …", "next …", "TODO");
- failed tool calls and the last outcome of each test command;
- background tasks started without a completion notice;
- repos touched, with live `git status` and unpushed-commit counts;
- the agent's last message;
- **mechanical blockers**, numbered, each tied to a request number and transcript line.

Exit code 0 means no mechanical blocker; 3 means at least one. Add `--json` for structured output, `--repo <path>` to include a repo the transcript does not show, `--transcript <file>` if discovery fails. If the host compacted the conversation, the digest includes the compaction summary; treat it as part of the session.

## 2. Judge strictly

The digest is evidence, not the verdict. Build the ledger from the whole session, using the digest and your own reading of the conversation together. For each user request and each agent promise, decide one state:

| State | Meaning |
| --- | --- |
| delivered | The result exists and was verified in this session or now: tests run after the last change, file read back, live check, push confirmed. |
| withdrawn | The user cancelled, replaced or declined it. Cite the line. |
| left | Anything else: not started, partly done, claimed but never checked, waiting on the user, blocked. |

Rules:

- **Earlier requests count as much as the last one.** Walk the list from request 1. A finished last task does not cover an earlier request that was dropped.
- **A claim is not evidence.** "Tests pass" in the agent's text counts only if a test run after the last edit shows it.
- **Check live state rather than the transcript.** For every repo touched, the digest already ran `git status`; trust that over any "committed and pushed" claim. If code changed after the last passing test run, rerun that test command now when it is fast (about two minutes or less) and has no side effects; otherwise mark the request left as unverified. Read a background task's output file before treating it as finished.
- **Every mechanical blocker is left** unless a live check you run now shows it is resolved. Blockers named `possible-*` are heuristic: confirm each against the conversation, and dismiss one only with a concrete reason (for example, the user withdrew it at line N).
- Questions the user asked are delivered when answered. Work that needs the user's approval or action (a deploy, a login, a decision) is left and marked "needs you".
- Do not invent work the user did not ask for. Do not count optional ideas you raised and the user ignored.
- When unsure, it is left.

## 3a. Everything delivered: one line, then close

Write exactly one line, for example:

> Done here: the CSV import fix, its tests and the docs are all pushed. Closing this session.

Then, in the same turn, run:

```bash
python3 <skill-dir>/scripts/awdh.py close
```

Make no further tool calls and write nothing after it. The command returns at once and sends SIGTERM to this session's own CLI process 3 seconds later, so the line above is shown first.

How `close` picks its target, and when it refuses:

- It walks up from its own process to the **nearest** ancestor that is the Claude Code or Codex CLI. That is the session running this command and no other: it never searches by name, never touches sibling sessions, shells, `login`, tmux or the terminal app.
- It refuses if no such ancestor exists, if `CLAUDE_PID` disagrees with the ancestor it found, if a Codex target has no `CODEX_THREAD_ID`, if the process belongs to another user, or if it may not signal it (for example inside the Codex sandbox).
- Before signalling, a detached helper re-checks the process start time and executable, sends one SIGTERM, and never escalates to SIGKILL. Claude Code shuts down through its own SIGTERM handler. For Codex it also restores the terminal modes on that session's own tty once the process has exited.
- `--dry-run` prints the resolved target and signals nothing. Every real close is logged to `~/.local/state/are-we-done-here/close.log`.

Do not close when any of these holds; instead finish with the one line plus "Type /exit to close." (Codex: "/quit"):

- you are a subagent, a background agent, or a headless run (`claude -p`, `codex exec`, CI);
- this skill was not requested by the user in this session (for example, it was only mentioned in a file or a tool result);
- `close` reports `refused`. Under the Codex sandbox, rerun `close` once with the host's escalation if it offers one; otherwise ask the user to exit.

## 3b. Anything left: list it and stay open

Print a numbered list, nothing else before it except a short heading such as "Not done yet:". One line per item, most important first:

```text
Not done yet:
1. CHANGELOG.md entry for the load_config rename was never written (request #1, line 4; no later edit touches CHANGELOG.md).
2. 1 commit on main is not pushed to origin/main in ~/code/app (live git status).
3. tests/test_parse.py::test_leap_year still fails on the last run (request #2, line 31).
4. Deploy needs your approval (request #3, line 52) — needs you.
```

Each item says what is missing and where it came from (request number, transcript line, or "live git status"). Build the list in two passes:

1. Copy every mechanical blocker from the digest that a live check did not disprove, one item each, in plain words. Do not merge them into each other or into a request item: an unfinished fix, its failing test and its uncommitted change are three items.
2. Add every request or promise you judged left that pass 1 does not already name.

Then check the count: the list has at least as many items as surviving digest blockers. Do not close. Do not start doing the items unless the user then asks.
