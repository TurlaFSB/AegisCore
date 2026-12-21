# Working together

Pranav coordinates the work. Agree on one writer, a small change and an acceptance check before starting. Review each pushed change before the next task begins.

Pranav names the one active writer and records the agreed starting SHA. If the remote head changes while work is in progress, stop and return the intervening diff for review before resuming. Pranav closes the review before handing writing access to anyone else. Only Pranav authorizes and performs a fast-forward of `main`, after checking the reviewed `dev` head, the laptop evidence and that the validated code is unchanged. Contributors never update `main`.

## Publishing a change

1. Fetch `origin/dev`. Read the current README, evaluation protocol and relevant code. Check local changes and record the starting commit.
2. Work on `dev` only. Preserve other contributors' changes and keep each commit focused. Do not create additional branches or modify `main`.
3. Run the relevant checks and inspect the full diff. Fetch again before publishing. If the remote head moved, stop for the review described above. Reconcile the intervening changes and repeat the checks only after that review.
4. Push directly to `dev` as a normal fast-forward. Never force-push. Verify the published commit and share its link, purpose, commands, observed output, untested assumptions and next action.

## Independent review

Review the exact change against its parent. For a multi-commit handoff, also inspect the full range. Identify the strongest simpler alternative to a proposed design and state what evidence would distinguish it. Give a file and line, impact and reproduction step for each defect. Record disagreements and resolve them with evidence. A correction goes into a new commit.

## Experiments and publication

Run laptop-dependent checks from the repository root. Confirm the revision and record local changes. Link each result to the run ID and revision that produced it. Distinguish planned tests from measured results.

Keep experiments isolated with synthetic subscribers. Use a restricted action interface. Separate phone-side measurement from Guard and Sentinel. Retain negative results and explain excluded trials. Keep credentials and raw local data private.

Write concise technical documentation. Preserve authorship, required credits and the model identifiers, settings and input versions needed to reproduce experiments. Omit optional branding and automated sign-offs. Keep a private contribution record for the paper or report and check the venue's disclosure requirements before submission. For IEEE submissions, consult the [author guidance](https://open.ieee.org/author-guidelines-for-artificial-intelligence-ai-generated-text/).
