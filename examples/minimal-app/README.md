# Minimal App

Minimal App service

Built on the [papita framework](https://github.com/Elmorralito/papita-project-framework)
v0.1.1. Pull template changes with `copier update`: it updates the plumbing (CI,
chart, Dockerfiles, hygiene files) and leaves the starter code (`backend/src`, `backend/tests`,
`frontend/src`, `compose.yaml` and the READMEs) to you.

## Layout

| Path | Contents |
| --- | --- |
| `backend/` | FastAPI service (`minimal_app`): domain, application, infrastructure and presentation layers; one image with the `api` commands |
| `deploy/chart/` | Helm chart on the papita-app-lib library chart, with dev, preprod and prod overlays |
| `deploy/scripts/papita-deploy.sh` | Guarded deploy to the lab; preprod and prod deploy only through GitOps |
| `compose.yaml` | Local stack, the API |
| `.github/workflows/` | CI (one required check, `CI gate`), release and manual deploy |

## First steps

Needs Poetry 2.5 or newer: older releases cannot fetch the framework, whose repository uses
SHA-256 commit ids.

```bash
cd backend && poetry lock && cd ..
scripts/export-requirements.sh      # hash-pinned requirements for the image
scripts/vendor-chart.sh             # vendors papita-app-lib into deploy/chart/vendor
papita agents init --root . && papita agents verify --root .
cp .env.example .env                # fill every value with: openssl rand -hex 32
make up
```

Then check `http://127.0.0.1:8000/health/ready` and `http://127.0.0.1:8000/api/v1/info`.

## Everyday commands

```bash
make test lint                      # backend tests, lint and types
make helm-check                     # lint the chart and render every overlay
make requirements                   # after any dependency change and poetry lock
make deploy-plan                    # what a lab deploy would change (read-only)
```

## Before the first release

- Replace the placeholders: `<org>`, `<cluster>` and the secret store in `deploy/chart/values*.yaml`,
  the hosts (`*.example.internal`), the CIDRs (`192.0.2.0/24`) and `<runner-label>` in the workflows.
- Do the one-time GitHub and Argo CD setup described in the framework's
  `examples/github-workflows/README.md`.
- `papita doctor project --root .` and `papita doctor secrets --root .` are clean.

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).
