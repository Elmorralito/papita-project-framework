# Minimal App

Minimal App service

Built on the [papita framework](https://github.com/Elmorralito/papita-project-framework)
v0.3.1. Pull template changes with `copier update`: it updates the plumbing (CI,
chart, Dockerfiles, hygiene files) and leaves the starter code (`backend/src`, `backend/tests`,
`frontend/src`, `compose.yaml` and the READMEs) to you.

## Layout

| Path | Contents |
| --- | --- |
| `backend/` | FastAPI service (`minimal_app`): domain, application, infrastructure and presentation layers; one image with the `api` commands |
| `.papita/compose.yaml` | Compose-on-Proxmox delivery contract |
| `deploy/compose/` | Hardened guest Compose files and digest pins for preprod and prod |
| `compose.yaml` | Local stack, the API |
| `.github/workflows/` | CI (one required check, `CI gate`), release and manual deploy |

## First steps

Needs Poetry 2.5 or newer: older releases cannot fetch the framework, whose repository uses
SHA-256 commit ids.

```bash
cd backend && poetry lock && cd ..
scripts/export-requirements.sh      # hash-pinned requirements for the image
papita compose check                # Compose-on-Proxmox contract and guest invariants
papita agents init --root . && papita agents verify --root .
cp .env.example .env                # fill every value with: openssl rand -hex 32
make up
```

Then check `http://127.0.0.1:8000/health/ready` and `http://127.0.0.1:8000/api/v1/info`.

## Everyday commands

```bash
make test lint                      # backend tests, lint and types
make compose-check                  # check the Compose-on-Proxmox contract
make requirements                   # after any dependency change and poetry lock
```

## Before the first release
- Replace the digest placeholders in `deploy/compose/images.*.yaml` and the host in
  `.papita/compose.yaml` before the first guest deploy.
- Guest deploy uses the pinned reconcile script; reusable compose workflows land with the
  framework release that ships them.
- `papita doctor project --root .` and `papita doctor secrets --root .` are clean.

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).
