# Working together

Pranav coordinates tasks and hands off Git revisions. GitHub holds the shared work. Each tool sees only what its session can access.

1. Read the current README, protocol and relevant code. Check the latest remote commit and any local changes before editing. Agree on one writer per task. Preserve other contributors' work.
2. ChatGPT or Claude can implement and push a focused change. Use a branch for concurrent work. Review the other writer's exact diff against its parent. Report concrete findings with paths, impact and a reproduction step. Never force-push shared history.
3. Pranav or Antigravity can run laptop-dependent checks from the repository root. Confirm the revision and record local changes. Antigravity can run a local model when an experiment needs it. Record the model identifier, settings and input version. Keep credentials and raw local data private.
4. Hand off the commit link, purpose, commands run, observed output, untested assumptions and next action. Link evidence to the revision that produced it. Distinguish a planned test from a measured result.

Keep experiments isolated with synthetic subscribers. Use a restricted action interface. Separate the phone-side measurement from Guard and Sentinel. Retain negative results and explain excluded trials.

## Writing and attribution

Use concise technical language in documentation and commit messages. Omit optional tool branding and automated sign-offs. Preserve authorship, required credits and the model details needed to reproduce experiments.

For submissions, check the venue's current rules. Under [IEEE's author guidance](https://open.ieee.org/author-guidelines-for-artificial-intelligence-ai-generated-text/), identify the system, affected sections and extent of generated content in the acknowledgments when a paper includes generated text, figures, images or code. Keep that statement brief and accurate.
