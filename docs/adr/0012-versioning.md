# ADR-0012: Versioning and consumption

**Status:** Accepted

## Decision

The whole monorepo shares one SemVer line, tagged `vX.Y.Z`. Conventional Commits drive python-semantic-release, the de facto standard for Python release automation. Each artifact carries the same version:

- **Python:** a git dependency with a `subdirectory`, pinned by tag. PyPI publishing can be added later without changing import names.
- **TypeScript:** a pnpm git dependency with a `path:` selector at the tag. A registry (npmjs or GitHub Packages) can be added later.
- **Helm:** `oci://ghcr.io/<owner>/charts/papita-app-lib:<X.Y.Z>`.
- **Workflows:** referenced by commit SHA, with the tag in a comment. Dependabot updates the SHA.
- **Template:** `copier copy` or `copier update` with `--vcs-ref vX.Y.Z`.

Breaking changes require a major version bump and a migration note in `docs/UPGRADING.md`.
