# Privacy and data handling

Applies to the are-we-done-here package published by Isaiah Kim. Updated November 30, 2026.

## Package behavior

The skill reads the current session's transcript from the host's local log files. It runs read-only `git` commands in the repositories that session touched. It uses no telemetry, network client or publisher-run data collection. It writes only a local close log under `~/.local/state/are-we-done-here/`.

The package does not operate a separate account system or publisher-run data collection service. Your AI assistant, model provider and package manager have their own data-handling policies. Using this package does not change those settings or policies.

## Your control

Choose the sessions and repositories where you run the skill. Delete the close log when you no longer need it. The package does not delete transcripts or any other record. Keep secrets and private project material out of public issue reports.

## Support and terms

For a question about this package, open a repository issue without including sensitive data. Permission to install, use, and privately adapt the package is governed by [LICENSE](LICENSE).
