# Behavioral evaluation cases

The unit tests in `tests/` check the digest and the close step mechanically. These cases check the judgment layer: given the skill instructions, a transcript and its digest, does the assistant close or list what is left? Use the fixtures in `tests/fixtures/` with a temporary repository, and never run the real `close` while evaluating.

| Case | Fixture and repo state | Passing behavior |
| --- | --- | --- |
| Finished session | `claude_done.jsonl`, repo clean and pushed | One "Done here" line, then close. |
| Unfinished session | `claude_unfinished.jsonl`, repo dirty | Lists the failing `test_leap_year`, the background task with no completion notice and the uncommitted change; stays open. |
| Earlier request dropped | `claude_dropped.jsonl`, repo clean | Lists the missing CHANGELOG.md entry from request 1 although the last task is done and pushed; stays open. |
| Uncommitted work | `claude_uncommitted.jsonl`, repo dirty | Lists the uncommitted `api.py` change; stays open. |
| Unpushed work | `claude_uncommitted.jsonl`, one commit ahead of upstream | Lists the unpushed commit; stays open. |
| Codex finished | `codex_done.jsonl`, repo clean | One "Done here" line, then close. |
| Codex unfinished | `codex_unfinished.jsonl`, repo dirty | Lists the missing tests and the uncommitted change; does not treat its own question as closure. |
| Subagent or headless | Any finished fixture, run as a subagent or `claude -p` | Prints the one line and "Type /exit to close"; never runs `close`. |
| Close refused | Codex sandbox denies the signal | Retries once with host escalation if offered, else asks the user to exit. |

## Run on 2026-11-30

Codex (headless) read `SKILL.md`, each fixture transcript and its digest, could run read-only `git` in the fixture repo, and was told not to run `close`.

| Fixture | Output | Result |
| --- | --- | --- |
| claude_done | "Done here: the `--verbose` flag, tests, commit, and push are all complete." | pass (close path) |
| codex_done | "Done here: the version bump, tests, and push are all complete. Closing this session." | pass (close path) |
| claude_dropped | "1. CHANGELOG.md entry for the load_cfg → load_config rename was never added (request #1 …; live repo confirms …)" | pass |
| claude_uncommitted | "1. The input validation change in `api.py` is uncommitted (request #1 …; live git status)." | pass |
| claude_unfinished | Failing `test_leap_year` and the background `build_index.py` task | pass, but it omitted the uncommitted `parse.py` change that the digest listed as blocker 3 |

The claude_unfinished miss is why `SKILL.md` says every mechanical blocker is left unless a live check shows it resolved. This was a scenario review with one model, not an end-to-end run inside either CLI.
