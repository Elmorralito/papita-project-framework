# ADR-0013: Public-repo exposure policy

**Status:** Accepted. The repository is treated as public.

## Decision

1. **No real environment data in this repository.** That covers credentials, IP addresses, CIDRs other than RFC-reserved documentation ranges, hostnames, tailnet names, emails, cloud account, pool or client IDs, tenant or company names, and kubeconfig paths. Use `<PLACEHOLDER>` or documentation values such as `192.0.2.0/24` and `example.internal`.
2. **Scanning at every stage:** gitleaks runs in pre-commit, on pull requests, and weekly over the full history. The gitleaks configuration adds custom rules for RFC1918 addresses, `*.ts.net`, AWS ARNs and IDs, and Cognito pool IDs. Allowlists are path-and-regex specific, never a blanket directory.
3. **Second-line scan:** `papita doctor secrets` performs the same checks for generated apps and runs as a template CI step.
4. **Environment identifiers** live in SSM Parameter Store or in GitHub repository variables, never in values files.
5. **Agents** are forbidden by rule from reading or quoting secret-bearing files (see `rules/core/secrets-hygiene.mdc`).
