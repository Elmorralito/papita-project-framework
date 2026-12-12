---
name: pr-description
description: >-
  Draft a pull request title and body from the whole branch and the repository's PR
  template, reporting only checks that were actually run. Use when the user asks for a PR
  description, PR body, PR summary, or to open or update a pull request.
---

# PR description

Produces text for a human to paste or approve. Creating or editing the PR on GitHub is a
write: ask first.

## Steps

1. Find the base branch (`git merge-base HEAD origin/main`, or the branch the user names) and
   read the **whole** range: `git log --oneline <base>..HEAD` and `git diff --stat <base>...HEAD`,
   then the diffs of the files that matter. Never describe only the last commit.
2. Read `.github/PULL_REQUEST_TEMPLATE.md` if present and keep its section order.
3. Title: a Conventional Commit header (`feat(scope): imperative summary`) describing the
   squash-merged change, at most 72 characters. Use `!` for breaking changes.
4. Body:
   - **Summary**: what changed and why, in two to four sentences.
   - **Changes**: grouped by area, with paths.
   - **Verification**: only commands that were run in this session or are visible in CI,
     each with its result. If nothing was run, say so.
   - **Risk and rollout**: migrations, config or secret changes, feature flags, rollback.
   - **Breaking changes**: required migration steps (mirror them in `UPGRADING.md`).
   - **Linked issues**: `Closes #N` only when the issue is fully done.
5. Scrub the text: no tokens, real hostnames, IPs, emails, account ids or customer data. Use
   placeholders such as `app.example.com` and `192.0.2.10`.

## Do not

- Invent test results, coverage numbers or reviewers.
- Paste large diffs or secrets-scan findings verbatim.
- Run `gh pr create` or `gh pr edit` without explicit approval.
