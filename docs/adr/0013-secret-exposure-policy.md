# ADR-0013: Public-repo exposure policy

**Status:** Accepted. The repository is treated as public.

## Decision

1. **No real environment data in this repository.** That covers credentials, IP addresses, CIDRs other than RFC-reserved documentation ranges, hostnames, tailnet names, emails, cloud account, pool or client IDs, tenant or company names, and kubeconfig paths. Use `<PLACEHOLDER>` or documentation values such as `192.0.2.0/24` and `example.internal`.
2. **Scanning at every stage:** gitleaks runs on every pull request and push through `reusable-secret-scan` (the pushed range, or the full history with `full-history: true`), pinned and checksum-verified. *Planned:* gitleaks in a pre-commit base, a weekly full-history run, and a `.gitleaks.toml` with custom rules for RFC1918 addresses, `*.ts.net`, cloud account ARNs and IDs, and identity-pool IDs. Allowlists are path-and-regex specific, never a blanket directory.
3. **Second-line scan:** `papita doctor secrets` performs those identifier checks and runs in the same `reusable-secret-scan` job (`papita-doctor: true`).
4. **Environment identifiers** live in a secret store supported by External Secrets (for example a cloud parameter store) or in GitHub repository variables, never in values files.
5. **Agents** are forbidden by rule from reading or quoting secret-bearing files (see `rules/core/secrets-hygiene.mdc`).
