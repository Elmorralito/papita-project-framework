# Upgrading

Every release tag `vX.Y.Z` covers the Python package, the TypeScript packages, the Helm
library chart, the reusable workflows and the template (ADR-0012). Upgrade them together. How releases are cut: [releasing.md](releasing.md).

## Procedure

1. Read the section below for every version between your current tag and the target.
2. Run `copier update --vcs-ref <target-tag>` and resolve conflicts.
3. Bump the Python and TypeScript git dependencies, the chart dependency and the workflow
   SHAs (Dependabot opens these PRs for workflows).
4. Run `papita agents sync`, then `papita doctor project .` and the full test suite.
5. Deploy to preprod before prod.

## Breaking changes

Each major version gets a section here listing what changed, why, and the exact steps to
migrate. Minor and patch releases never require one.

### Unreleased

No releases yet.
