# Are We Done Here

<img src="assets/banner.png" width="100%" alt="/are-we-done-here: the exit check for coding agents. A clay robot holds up a green checklist with every item ticked.">

This skill checks the question you ask at the end of a Codex or Claude Code session: are we done here?

The skill reads every request, promise, failed test, background job and open question in the session. It checks the real state, including `git status` and unpushed commits in the repositories the session touched, instead of trusting the transcript. If everything was delivered and verified, it prints one line and closes the session. If anything remains, it prints a numbered list tied to the request or transcript line that produced each item and stays open.

<img src="assets/fig-flow.png" width="100%" alt="Three panels show the following. In panel 1, the robot kneels and reads a long scroll for the whole session. In panel 2, every line on its green checklist is ticked, and the robot stands at an open door ready to leave. In panel 3, two lines remain open, a red X floats above the robot, the door stays shut, and the robot shows the checklist to the person.">

## Example

Earlier in the session, you asked for a rename and a CHANGELOG entry. You then asked for a README fix. The README fix was the last task, it was pushed, and the tests pass.

```text
are we done here?
```

The skill checks the first request, finds that no later step changed CHANGELOG.md, and stays open with that item listed:

```text
Not done yet:
1. CHANGELOG.md entry for the load_config rename was never written (request #1, line 4; no later edit touches CHANGELOG.md).
```

After you write and push that entry, the skill prints one line and closes the session.

```text
Done here: the rename, the CHANGELOG.md entry and the README fix are pushed, and the tests pass. Closing this session.
```

The check treats transcript claims as unverified. Tests count only when they ran after the last change. The skill lists work that needs your approval as remaining and marks it as needing you. When the state is uncertain, the skill leaves the item open.

## Install in Claude Code

From a Claude Code session:

```text
/plugin marketplace add kyisaiah47/are-we-done-here
/plugin install are-we-done-here@are-we-done-here-marketplace
```

Start a new session. Then ask the question or invoke the skill:

```text
are we done here?
/are-we-done-here:are-we-done-here
```

## Install in Codex

```bash
codex plugin marketplace add kyisaiah47/are-we-done-here
codex plugin add are-we-done-here@are-we-done-here-marketplace
```

Start a new session. Then ask the question or invoke the skill:

```text
are we done here?
$are-we-done-here
```

For standalone installation, copy only `skills/are-we-done-here/` into a skill directory supported by your host. Preserve an existing skill with the same name instead of overwriting it unintentionally.

## How closing works

The skill only ends the session in which it runs. It follows its process tree to the nearest Claude Code or Codex process, checks that the process matches the session's environment, waits three seconds so the final line appears, and sends that process SIGTERM. It does not search by name or affect other sessions, shells or the terminal app. It never escalates to SIGKILL.

Claude Code shuts down through its SIGTERM handler. Codex exits, and the skill restores that session's terminal modes. The skill refuses to close when it cannot prove which session it is in, when it runs as a subagent or headless run, or when the host sandbox does not allow the signal. In those cases, it prints one line and asks you to type /exit.

<img src="assets/fig-close.png" width="100%" alt="Three panels show the following. In panel 1, the robot holds up a green checklist with every line ticked. In panel 2, the robot waves and walks out through its own door. In panel 3, its door is closed, while the two sessions on either side keep working with their doors open.">

| Runtime | Process it signals | Exit path |
| --- | --- | --- |
| Claude Code | Nearest `claude` ancestor, matched against `CLAUDE_PID` | SIGTERM, handled by Claude Code's own shutdown |
| Codex | Nearest `codex` ancestor, with `CODEX_THREAD_ID` set | SIGTERM, then the session's terminal modes are restored |

Preview the target without closing anything:

```bash
python3 skills/are-we-done-here/scripts/awdh.py close --dry-run
```

This skill pairs with Don't Stop Working, which carries a task through verified completion. This skill does not perform the remaining work. It audits the session, closes it when complete, or tells you what remains. See [Don't Stop Working](https://github.com/kyisaiah47/dont-stop-working).

## Validate a checkout

```bash
python3 -m unittest discover -s tests -v
claude plugin validate --strict .
```

The tests cover a finished session, an unfinished session, a session where the last task is done but an earlier request was dropped, and uncommitted or unpushed work in both transcript formats. The close tests signal only a disposable dummy process that each test compiles and starts itself.

## Package

Both hosts use one shared `skills/are-we-done-here/SKILL.md`. A standard-library Python script handles the transcript digest and close step. Root `plugin.json` provides the portable Agent Plugins manifest. `.claude-plugin/plugin.json` provides Claude packaging. Each host has its own repository marketplace catalog.

Copyright © 2026 Isaiah Kim. This is proprietary material distributed with permission for personal and business use; see [LICENSE](LICENSE).

## Privacy and terms

Read the [data-handling policy](PRIVACY.md) and [usage terms](LICENSE) before use.
