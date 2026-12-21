# Guides

Step-by-step guides for app repositories that build on the framework. The design behind each
step lives in [`docs/architecture/`](../architecture/overview.md) and the ADRs; these guides say
what to do, in which order, and how to tell that a step is done.

| Guide | Use it when |
|---|---|
| [Adopt the framework in an existing repository](adopt-existing-repo.md) | An app already exists and should move onto the framework one layer at a time |
| [Start a new project](new-project.md) | You are creating an app repository from scratch |
| [Update to a new framework release](updating.md) | Your app is on the framework and a new `vX.Y.Z` tag is out |
| [Deploy with Compose on Proxmox VE](deploy-compose-pve.md) | The app uses `deploy_target=compose-pve` and needs a local check or render |
| [Extend and customise the framework](extending.md) | Your app needs behaviour the framework does not ship, or needs a framework component to behave differently |

## Conventions used in every guide

- `vX.Y.Z` is a framework release tag and `X.Y.Z` its version. Every artifact of one release
  shares that version ([ADR-0012](../adr/0012-versioning.md)): pin all of them to the same tag.
- `<app>` is the app's DNS label, which is also its repository name. `<owner>` is the GitHub
  owner of the app repository.
- The paths assume this app layout: `backend/` (Python), `frontend/` (Node), `deploy/chart/`
  (Helm). The [example caller workflows](../../examples/github-workflows/README.md) assume the
  same layout. Adjust the paths if your repository differs.
- Items marked **planned** are designed but not shipped yet. Each guide gives the interim path.
- Secrets never go into git, documents or issues. Use placeholders in examples and keep real
  values in a secret store or in GitHub Environment secrets
  ([ADR-0013](../adr/0013-secret-exposure-policy.md)).
