# Compose-on-Proxmox delivery plan

> **Status: P2 in progress (Piggies prod live; save-ma-money prod deferred)** (updated 2026-12-28). Guest IDs, node names and Hatchet tenant
> names are placeholders; the real lab inventory stays in the lab repositories.
> P0 shipped (v0.3.0–v0.6.x + PR #31/#32/#33). P1 guests (`edge-a`, `edge-b`, `hatchet`, `CT-SMM`, `PIGGIES_PROD`) are live.
> `Piggies` prod (`v2.4.2`) is live and healthy on `PIGGIES_PROD`. `save-ma-money` prod deployment is **omitted/deferred from P2** (not ready for prod; `CT-SMM` remains provisioned and idle).

Add a Compose-on-Proxmox delivery target to papita-project-framework: a contract, CLI, reusable workflows and a guest-side reconcile script, with Helm kept as opt-in. Then adopt it in Piggies-VetPharma-Track and save-ma-money. The hub repo only consumes the contract. First stabilize the cluster, harden the TrueNAS storage layer (3-2-1 backups, smaller blast radius) and set up an attended operations routine.

**Out of scope (2026-12-21):** Piggies preprod. Ignore the existing K8s preprod environment. Do not create `CT-PREPROD`, do not migrate preprod, and do not use preprod as a rehearsal. Existing K8s preprod stays untouched until P5 retires the cluster. **P2 scope update (2026-12-28):** Omit deploying a prod version of `save-ma-money` in P2 (`CT-SMM` stays idle, LAN/Tailscale-only). `Piggies` prod (`v2.4.2`) is live on `PIGGIES_PROD`; remaining soak leads into P5 K8s retirement.

Placeholder key:

- `node-1` to `node-4`: the Proxmox cluster nodes.
- LXC guests: `CT-PG` (shared Postgres), `CT-MON` (monitoring), `CT-RUNNER` (CI runner), `CT-SYNC` (Argo CD sync runner), `CT-HATCHET` (Hatchet Lite), `CT-EDGE-A`/`CT-EDGE-B` (`edge-a`/`edge-b`) and `CT-SMM` (save-ma-money).
- `vm:CP`, `vm:W1`, `vm:W2`: the K8s control-plane and worker VMs.
- `PIGGIES_PROD`, `SMA_PROD`: Hatchet tenants and the guests or environments named after them.

## Research state (2026-12-16)

P0 shipped in v0.3.0/v0.3.1; Hatchet TLS defaults shipped in v0.4.0.
P-1 is in progress. P1–P5 are still pending. The 2026-12-16 research below is the original inventory.

### Verified (read-only)

- **Cluster and NAS:** a read-only check through the Proxmox VE and TrueNAS MCP servers on
  2026-12-16, re-verified about 21:50 UTC. Findings are in section 14.1: node membership and quorum,
  HA resource state, guest disk placement, pool layout and disk health, scrub and SMART history,
  NFS exports and clients, and the MCP tool gaps.
- **Hatchet behaviour outside K8s:** checked against the Hatchet docs on 2026-12-16 (section 17.1):
  addressing and token re-issue, the TLS default, cron skip semantics, worker heartbeats and drain,
  the UTC startup guard, and tenant limits.
- **App and hub repos:** the hub's `piggies-prod` Argo app layers `values.lab.yaml` then
  `values.public.yaml`, so the legacy outbox worker is off in prod; save-ma-money's Hatchet worker
  reads per-user Gmail tokens from the database, so it needs no shared `GMAIL_REFRESH_TOKEN`; and
  `barely-ai-agent` accepts its APIs (8080, 8009) from the lab LAN and the tailnet only.
- **Current lab tooling:** a review of papita-proxmox-lab (section 16.1). There is no committed
  sleep/wake schedule, and the runbook's vote and router assumptions are out of date.

### Decided

- Push-model CD through the self-hosted runner and a guest-side reconcile; Helm stays opt-in as
  `deploy_target=helm` ("Decisions (locked)").
- node-2 stays as a 4th node, so the nightly partial shutdown keeps a core pair awake. The sleep is
  suspended until gate G0 passes (section 16.2).
- C17 is unused: Piggies preprod is out of scope. Prod tenants share CT-HATCHET behind
  Caddy TLS (section 17.4).
- NAS tier 1 is approved, plus a small LAN replication box; the UPS work is NUT configuration only
  (section 14.3).
- Compose check refuses `HATCHET_CLIENT_TLS_STRATEGY=none` except loopback (section 17.6).
  The adapter plaintext rule stays loopback or cluster-local.
- C2: one `PIGGIES_PROD` guest at P4; the contract gets the optional `guests[]` field in P0 so a
  2x active/active move later is not a breaking change.
- C5: `PIGGIES_PROD` is a QEMU VM (public-facing, kernel isolation); `CT-SMM` stays an
  unprivileged LXC.
- C6, option (b): the AWS relay gets two upstreams with health checks, as a hub-plan change.
- save-ma-money: it runs in the lab K8s today (owner, 2026-12-16), so P2 is a migration; it
  consumes only the pinned `papita` CLI (no `.papita/project.toml`, no agent sync); and the Qwen
  finance model is wired to `barely-ai-agent` in P2.

### Open

- **Still to verify on the live lab:**
  - the QDevice's own vote count (`pvecm status` on a node, step 5b). On 2026-12-17 at about
    00:36 UTC the MCP showed 4/4 nodes online at 1 vote each, quorate, the QDevice connected (Net,
    LMS) and HA `shutdown_policy=freeze`, but it does not expose the QDevice votes;
  - node-2's failing `apt-get update`, its WoL MAC and its HA affinity (corosync now sees it
    online and the NAS sees its NFS session from its ring0 address, re-checked 2026-12-17);
  - why node-3 missed its wake;
  - the boot pool layout, where the system dataset lives, and whether `sde` and `sdb` are
    physically external;
  - the uncommitted live sleep/wake cron;
  - where save-ma-money's database lives today (P2 step 19; it runs in K8s, but the local
    `kubectl` credentials were rejected on 2026-12-16, so the namespace was not inspected).
- **Hatchet preflight** (section 17.2): engine version, database timezone, message-queue kind,
  keyset location and the limits flag.
- **Not measured yet:** the capacity, latency, availability and energy figures in sections 11 and
  16.7 are estimates. The 7-day baseline (P-1 step 5) has not started.

## Work items

| ID | Item | Status |
|----|------|--------|
| `stabilize-now` | P-1 incident triage (human-approved): node-3 back, ct:PG and vm:W1 started (operator, 2026-12-16); still open: find why node-3 missed its wake; finish the node-2 rejoin (apt-get update failing, WoL MAC, HA affinity; corosync membership and the NFS address are fixed as of 2026-12-17); take local-disk K8s VMs out of HA or accept restart-in-place | pending |
| `nas-tier0` | NAS tier 0: USB topology (mirror halves on separate controllers, no hubs, enclosure sleep off), USB-drop alerting, sdb cable, pg_test_fsync baseline, main_data_storage/pve child dataset plus disk moves, snapshot tasks, config export, scrub/SMART schedule, autotrim, backup placement, NFS ACL cleanup (including the unused oci-images export), CT-RUNNER rootfs to local-lvm. Keep HA NFS off `core-components`. Gated reconfigure: `main_data_storage` on ATA/internal `mirror-1` only (~1.8 TiB); USB `mirror-0` becomes a separate on-box pool and the snapshot/replication target (distinct from `nas-offbox`); vdev remove or rebuild, not a live pin; after off-box copy | pending |
| `nas-offbox` | Off-box copies: ZFS replication target (LAN) plus TrueNAS Cloud Backup to S3 in the selected Region; Postgres WAL/base backups (PITR) plus a streaming replica on local-lvm | pending |
| `nas-tier1` | NAS tier 1 (approved): new internal 3.5-inch CMR pool (SATA or HBA) migrated with zfs send/recv plus storage ID repoint, retiring the external USB pool; reuse HD710 Pro drives as rotating offline backups; mirror core-components and the boot pool; NUT on the existing managed UPS; second ZFS box (replication target and PBS) | pending |
| `mcp-fixes` | papita-proxmox-lab: fix truenas_list_disks (names arg); fix pve_list_tasks (drop the unsupported limit param on /cluster/tasks); grant the MCP token VM.Config.Options/VM.Audit on the CT-PG path; add snapshot/replication/cloud-backup/boot-state read tools and truenas_resilience_report; update ARCHITECTURE section 6 | pending |
| `lab-health` | papita-lab-health exporter on CT-MON plus Alertmanager rules (node offline, HA error/freeze, NAS, backup ages, NFS clients), optional daily digest | pending |
| `ops-runbooks` | TIPSNTRICKS: node maintenance mode procedure, disable auto-reboot in the upgrade cron, incident runbooks (node offline, HA error, NAS degraded/down, quorum, edge), monthly restore drill | pending |
| `contract` | Add .papita/compose.yaml JSON schema plus a Pydantic model in papita/cli/compose.py | done |
| `cli` | Implement papita compose check/render; make doctor project target-aware; add hub-snippets --target compose-pve; add tests | done |
| `reconcile` | Write tools/compose-reconcile/papita-compose-reconcile.sh with flock, allowlist, checksum verify, guest image-policy re-check, migrate via run --rm, up --wait, rollback, deployed.json; add bats tests | done |
| `workflows` | Add reusable-compose-check.yml, reusable-compose-sync.yml and reusable-compose-drift.yml (needs approval for .github/workflows edits) | done |
| `baseline` | Capture the pre-cutover baseline (node CPU/RAM over 7 days, CloudFront p50/p95/p99, deploy durations) using read-only tools | in progress |
| `decide-c2-c5` | Decided 2026-12-16: single prod guest with optional `guests[]` (C2), QEMU VM for Piggies prod and LXC elsewhere (C5), relay dual-upstream (C6) | done |
| `template` | Add deploy_target to copier.yml, compose-pve template files, gate the helm files, branch the deploy/release callers; regenerate the example; template-drift for both targets | done |
| `docs-agents` | Write ADR 0015, the deploy-compose-pve guide, the UPGRADING note, and the compose component rule plus skill reference | done |
| `release` | Cut a minor framework release via papita release (approval required). v0.3.0/v0.3.1 shipped; Hatchet TLS defaults shipped in v0.4.0 | done |
| `piggies` | Adopt in Piggies (replaces deferred Step 8 G2-G5): .papita/compose.yaml + deploy/compose/* for prod only (BFF :3000, api :8000 with B4 ALLOWED_HOSTS=api, Redis, Hatchet heavy/realtime, per-service /run/papita-secrets split, 180r/m edge limit), deploy.yml + compose-check in CI, D10/D2 hygiene. Preprod overlays and deploy-preprod.sh rewrite are out of scope | pending |
| `sma` | Adopt in save-ma-money: PPT issue + .strata pairing, .papita/compose.yaml + deploy/compose/* targeting save-ma-money-backend (UID 10001) & save-ma-money-web (nginx UID 101 :8080, external ALLOWED_HOSTS, outbound 443 for Gmail), DB on CT-PG, SHA-pinned deploy.yml + compose-check | pending |
| `hub-handoff` | Hub plan drafted in `papita-terraform-proxmox-lab` (`compose-pve-hub-migration-strategy.md`); H0 facts applied; H2–H6 not started | in progress |
| `contract-dryrun` | P0 step 11: dry-run papita compose check/render on scratch contracts for both apps. 2026-12-24 scratch check/render passed for Piggies and save-ma-money | done |
| `edge-strangler` | P1b: edge-gw pair in front of the existing K8s ingress, then flip the relay upstream (rollback: relay back to the K8s gateway) | pending |
| `hatchet-move` | P1c: Hatchet Lite to CT-HATCHET on the same CT-PG hatchet DB and the same signing keys (via SSM); repoint the K8s workers; acceptance-check | pending |
| `hatchet-preflight` | P1c preflight (section 17.2, read-only): engine version >= v0.80 for SDK v2, CT-PG timezone is UTC, current msgqueue kind, keysets exportable as files, SERVER_ENFORCE_LIMITS stays false | pending |
| `hatchet-tls` | P1c (section 17.3): Caddy TLS in front of Hatchet gRPC and dashboard on CT-HATCHET (DNS-01 cert), stable LAN DNS names, re-issue every tenant token with the new broadcast address and server URL | pending |
| `hatchet-placement` | Preprod guest-local Hatchet is out of scope. Limit the save-ma-money cron to awake hours (UTC) in P2. Prod uses the shared CT-HATCHET TLS path | pending |
| `hatchet-framework` | P0 (section 17.6): compose-pve template emits Hatchet TLS env by default; compose check fails `TLS_STRATEGY=none` except loopback. Adapter plaintext rule stays loopback / cluster-local. Shipped in v0.4.0 | done |
| `guests-provision` | P1: provision empty CT-SMM and Piggies prod guests on local-lvm with Docker, reconcile, ssm-sync, firewall negative tests. Do not provision CT-PREPROD | pending |
| `cutover-p2-p4` | P2 save-ma-money, then P4 Piggies prod (live digests, Hatchet worker handover, edge upstream flip, 24h warm rollback). P3 preprod is skipped | pending |
| `k8s-retire` | P5: soak 7-14 days with the K8s VMs off, then approved PRs and destroys for Helm/Argo/ESO/k8s-ha/CT-SYNC/k8s-csi and cleanup | pending |
| `power-import` | P-1 daily power: nightly sleep suspended by the operator since 2026-12-16 (4-node cluster); capture the uncommitted live sleep/wake cron (Pi or node) read-only, re-run QDevice setup after the node-2 join, verify the 4-node gate G0 (core pair + QDevice quorate), fix node-3 WoL, pause K8s-maintenance HA recovery inside 23:00-07:00 | pending |
| `power-contract` | P0: optional `envs.<env>.power` (`core`, `daytime`, or `on-demand`) in `.papita/compose.yaml`; compose check requires restart policy and `stop_grace_period` on workers | done |
| `power-controller` | P1: versioned papita-lab-power.sh plus sleep 23:00 / wake 06:30 systemd timers on the QDevice Pi (replaces the live cron), core-node placement, onboot/startup order, job calendar moves, one supervised night | pending |

## Migration strategy, step by step (master runbook)
Sections 1 to 17 below are the reference detail. This section is the order of execution.

### Principles
- **One change at a time.** The infrastructure move ships the exact image digests that are live today. App releases resume only after each cutover has soaked.
- **Strangler pattern.** New pieces go in front of the old stack first: `edge-gw` proxies to the existing K8s ingress before any app moves. Every flip is an upstream switch, and the old path stays warm until P5.
- **Rollback stays warm.** K8s is scaled down, then powered off, and destroyed only after the soak. Every phase below lists its rollback.
- **Human gates.** Every commit, push, release, deploy, `terraform apply` or `destroy`, shared-database change, workflow or `deploy/` or `.papita/` edit, and MCP write needs an explicit "yes" for that specific action.
- **Read before you write.** Each phase starts with read-only checks (MCP, `plan_only`, `terraform plan`, `compose check`).

```mermaid
flowchart TD
  pm1["P-1 Stabilize cluster and NAS"] --> p1["P1 Hub foundation"]
  p0["P0 Framework release"] --> p1
  p1 --> p1e["P1b edge-gw in front of K8s"]
  p1 --> p1h["P1c Hatchet to CT-HATCHET"]
  p1e --> p2["P2 save-ma-money"]
  p1h --> p2
  p2 --> p4["P4 Piggies prod"]
  p4 --> p5["P5 Soak and retire K8s"]
  p5 --> post["Post: NAS tier 1 and 2, docs, metrics review"]
```

Rough duration (estimate): P-1 about 1 week, with P0 running in parallel over 1 to 2 weeks; P1 1 to 2 weeks; P2 about 1 week including soak; P3 skipped; P4 1 day plus 1 week of soak; P5 1 to 2 weeks. About 5 to 7 weeks end to end.

### P-1. Stabilize the cluster and the NAS (papita-proxmox-lab; gate for P1)
1. **Triage the live incidents.**
   - Status (re-verified 2026-12-16 about 21:50 UTC): the operator brought node-3 back, `ct:PG` and `vm:W1` are `started`, and vm:CP was restarted on node-1 after about 25 aborted HA migrations to node-4 (its disk is on node-1's `local-lvm`). node-2 rejoined the cluster at 21:28 UTC and is kept as a 4th node.
   - Do:
     - Find why node-3 missed its wake. Its last HA heartbeat (04:00:22 UTC, which is 23:00 local) matches the live 23:00 sleep schedule, so the likely cause is a failed wake, not a crash. Check BIOS/NIC WoL, `pvenode config get --property wakeonlan`, and the Pi's wake logs (section 16.1).
     - Finish the node-2 rejoin: fix the failing `apt-get update`; set its WoL MAC; decide its HA affinity (no rule includes it today, and its LRM is idle). Re-checked 2026-12-17: corosync sees it online and TrueNAS sees its NFS session from its ring0 address, so the address mismatch is resolved.
     - HA for the K8s VMs (vm:CP, vm:W1, vm:W2): their OS disks are on node-local `local-lvm`, so HA can only restart them in place, and every relocation attempt aborts. Remove them from HA (`ha-manager remove`) or accept restart-in-place, and keep them out of node-affinity rebalancing.
   - Gate: approval for each live action.
   - Verify: `pve_cluster_health` shows 4/4 online; `pve_get_ha_status` shows no `error`, `freeze` or `migrate`; `pg_isready` on CT-PG succeeds; TrueNAS lists node-2's NFS session from its ring0 address.
2. **Stop the freeze trap.**
   - Do: disable automatic reboots in the node upgrade cron, and document node maintenance mode (section 15.3).
   - Verify: the cron file on all 4 nodes; one maintenance-mode rehearsal on node-4.
3. **NAS tier 0** (sections 14.3 and 14.3a).
   - Do:
     - Fix the USB topology: each mirror half on its own controller, no hubs, enclosure sleep off.
     - Replace the cable on `sdb`.
     - Enable `autotrim` on the SSD pool, and move the scrub schedule clear of the vzdump window.
     - Create snapshot tasks (hourly, daily, weekly).
     - Set up the weekly encrypted config export.
     - Turn on alerting: TrueNAS alert services plus the Graphite exporter into CT-MON.
     - Pool roles (live read 2026-12-21): keep HA NFS on `main_data_storage`. Do not move it to `core-components` (unmirrored stripe, ~440 GiB free). A later gated reconfigure shrinks `main_data_storage` to ATA/internal `mirror-1` only (`sdb`+`sde`, ~1.8 TiB) and builds a USB pool on `mirror-0` (`sdf`+`sdg`, ~3.6 TiB) as the on-box snapshot/replication target. Off-box copies stay in `nas-offbox`. That needs an off-box copy of current data and either a vdev remove or a pool recreate; it is not a live pin, and it does not replace tier 1.
   - Gate: approval for NAS writes. This is WebUI work; MCP has no snapshot tools yet.
   - Verify: a snapshot exists and is under 2 hours old; a test alert arrives; SMART 199 stops increasing.
4. **First off-box copy and a restore drill.**
   - Do: TrueNAS Cloud Backup to S3 in the selected Region, covering vzdump archives, the config export and a scheduled `pg_dump`. Record a `pg_test_fsync` baseline on CT-PG. Run `pct restore` to a scratch VMID and do not start it (same-IP rule).
   - Verify: the restore succeeds, and the off-site backup is under 26 hours old.
5. **Start the baseline capture** (section 11): node CPU and RAM, CloudFront p50/p95/p99, and deploy durations, for 7 days or more, running in the background.
5b. **Make the daily shutdown safe today** (section 16).
   - Status: the operator suspended the nightly sleep on 2026-12-16, because node-2's join made the cluster 4 nodes and the 3-node vote math no longer holds. It stays suspended until G0 passes.
   - Do: capture the uncommitted live sleep/wake cron or timer (Pi and nodes) read-only into the repo as the starting point. Proxmox expects the QDevice to be removed before a node joins and set up again afterwards, so run `pvecm status` first; if the QDevice votes do not match the 4-node layout, `pvecm qdevice remove` then `pvecm qdevice setup` (approved, in a window). Verify the 4-node gate G0 (section 16.2): the core pair plus the QDevice are quorate on their own. Turn off `ENABLE_HA_RECOVERY` in the 03:15 K8s maintenance run while peers sleep.
   - Gate: approval for SSH reads on the Pi and for every config change. If G0 fails, keep the nightly peer shutdown suspended (fencing risk).
   - Verify: one night where both peers wake by 06:45 and `pve_get_ha_status` shows no `freeze`.
- **Exit gate:** the P-1 criteria in section 13.

### P0. Framework release (papita-project-framework; runs in parallel with P-1)
6. Open an issue and branch `feat/<PREFIX>-<NNN>-compose-pve-delivery`. Build the contract schema and model plus the `papita compose check` and `render` CLI and tests (sections 1 and 2).
7. Write `tools/compose-reconcile/papita-compose-reconcile.sh` with bats tests and shellcheck (section 3).
8. Add the reusable workflows `compose-check`, `compose-sync` and `compose-drift` (section 4). Gate: approval for `.github/workflows/` edits.
9. Add the Copier `deploy_target`, the template files, the regenerated example, and template-drift for both targets (section 5).
10. Write ADR 0015, the deploy guide, `UPGRADING.md`, and the `compose` agent rule and skill reference (section 6).
11. **Validate the contract against both real apps before releasing.** Draft `.papita/compose.yaml` for Piggies and save-ma-money in a scratch checkout (not committed), then run `papita compose check` and `render`. Any field one of them needs that the schema lacks gets fixed here, not after release. That includes UID 101, per-service `env_file`, tmpfs lists, external `ALLOWED_HOSTS`, the optional `guests[]`, and the read-only score-head file.
11b. **Hatchet off-K8s in the framework** (section 17.6): the `compose-pve` template's Hatchet block defaults to TLS, and the `papita.jobs.hatchet` plaintext rule for Compose service names is decided (today it only allows loopback and `*.svc`).
12. Release a minor version through `papita release`. Gate: approval for the tag. Record the release commit SHA for the consumers' pins.
- **Exit gate:** tagged release, all framework checks green.

### P1. Hub foundation (papita-terraform-proxmox-lab plus papita-proxmox-lab; separate hub plan)
13. **Hub groundwork.**
    - Do: the `connectors/compose.clients.registry.yaml` schema; pve-firewall security groups (edge, app, stateful, runner, monitor); a reusable `lxc-guest` profile for Compose guests (Debian 13, `nesting=1,keyctl=1`, Docker and containerd pinned, `userland-proxy: false`); an installer for `papita-ssm-sync` (systemd ordered before Docker) and the pinned reconcile script; per-environment SSH deploy keys stored as GitHub Environment secrets.
    - Gate: `terraform plan`, shown to you, then approval, then Atlantis apply.
14. **Decisions before provisioning app guests (all decided 2026-12-16):** C2, one prod guest with the optional `guests[]` field; C5, `PIGGIES_PROD` as a QEMU VM and `CT-SMM` as LXC; C6, the relay gets two upstreams. C17 and `CT-PREPROD` are out of scope.
15. **P1b. edge-gw in front of K8s (strangler).**
    - Do: build CT-EDGE-A/B (Caddy with route53 and ratelimit modules, Tailscale with persistent state, Keepalived VIP). Routes initially point at the existing K8s ingress, so nothing behind it changes. Add LAN DNS records.
    - Flip: change the relay upstream list (C6) from the K8s public gateway to edge-gw, keeping `X-Origin-Verify` and the 180 req/min limit.
    - Verify: smoke through CloudFront, latency within baseline plus 10%, Cognito login works.
    - Rollback: point the relay upstream back at the K8s Tailscale gateway, which stays running.
16. **P1c. Hatchet Lite to CT-HATCHET** (shared by both apps, so it moves once; details in section 17).
    - Preflight (read-only, section 17.2): engine version, CT-PG timezone, message-queue kind, keyset export, limits flag.
    - Do: CT-HATCHET runs a digest-pinned `hatchet-lite` (never `hatchet-lite-dev`) against the **same `hatchet` database on CT-PG**, with the **same keysets** loaded through `SERVER_ENCRYPTION_*_KEYSET_FILE` from `/run/papita-secrets` (SSM). That keeps the tenants (`PIGGIES_PROD`, `SMA_PROD`) and their run history. Ignore the `PIGGIES_PREPROD` tenant.
    - Tokens: the signatures stay valid, but every existing token embeds the in-cluster addresses (`hatchet-lite-grpc.orchestrator.svc.cluster.local:7070` and an in-cluster `server_url`), and Hatchet requires re-issuing tokens after the broadcast address or server URL changes. **Re-issue one token per in-scope tenant** (`PIGGIES_PROD`, `SMA_PROD`) after CT-HATCHET is configured, store them in SSM, and retire the old ones.
    - TLS (section 17.3): Caddy on CT-HATCHET terminates TLS for gRPC and the dashboard with a DNS-01 certificate. Hatchet listens only on loopback inside the guest.
    - Cutover: scale the K8s `hatchet-lite` to 0, start CT-HATCHET, and repoint the K8s workers to `hatchet-grpc.<LAB_DOMAIN>:443` with `HATCHET_CLIENT_TLS_STRATEGY=tls` and the new token. Through the hub Helm path, this is a values and Secret change plus a NetworkPolicy egress rule to CT-HATCHET:443. Cron ticks that come due while neither engine is up are skipped, not replayed (section 17.1), so do this outside the daily 06:00 UTC run.
    - Gate: approval for each step.
    - Verify: `acceptance-check.sh` passes, workers in `PIGGIES_PROD` and `SMA_PROD` pick up tasks, a worker stream survives 1 hour and a Caddy reload, and `SCHEDULING_TIMED_OUT` stays flat for the core tenants.
    - Rollback: stop CT-HATCHET, scale the K8s Hatchet back up, and revert the host, TLS strategy and token (keep the old tokens until the 24-hour soak ends).
17. **Monitoring before any app moves.** CT-MON scrapes edge-gw, CT-HATCHET and the future guests. Deploy the `papita-lab-health` exporter and alert rules (section 15.1).
18. **Provision empty app guests.**
    - Do: CT-SMM (save-ma-money) and PIGGIES_PROD (one QEMU VM, per C2 and C5; CT-SMM is LXC), both on `local-lvm`, with Docker, the reconcile allowlist and secrets synced from the existing `/papita/lab/<app>/<env>/*` SSM paths (the same parameters ESO uses today). Do not provision CT-PREPROD.
    - Verify: reconcile `status` answers on each guest. Firewall negative tests: forbidden sources cannot reach the app ports, and egress to RFC1918 is blocked except the allowed services.
18b. **Daily power controller** (section 16.3 and 16.4).
    - Do: place the core guests on the core node (HA node-affinity), set `onboot` and the startup order, move the job calendar (section 16.5), and install the versioned `papita-lab-power.sh` with the sleep and wake timers on the QDevice Pi. That replaces the live cron.
    - Gate: approval for the Pi install, the guest config changes and the timer enable.
    - Verify: one supervised night (S15), then a forced wake failure on a test node (S16) raises an alert within 15 minutes.

### P2. save-ma-money (lowest blast radius, already Compose-first)
19. **Read-only discovery:** confirm where save-ma-money runs today (K8s namespace and replicas) and where its database lives. This is the open question from `MISC-CORE-RECOVERY.md`. Also confirm the Hatchet tenant `SMA_PROD` token.
20. **Repo changes** (section 8.2).
    - Do: a PPT issue (`ops/PPT-NNN: [infra] …`); add `.papita/compose.yaml`, `deploy/compose/*` and SHA-pinned callers (`compose-check`, `deploy.yml`); update `.strata/` and the stale `project_structure.mdc`.
    - Gate: approval for workflow and `deploy/` edits and for the commit and PR.
    - Verify: CI green, including `compose-check`.
21. **Database.**
    - Do: create the role and database on CT-PG (a shared-database change, so it needs approval). If data exists elsewhere, `pg_dump`, then `pg_restore` with writers frozen.
    - Verify: row counts match.
22. **First deploy to CT-SMM** through `deploy.yml` (environment approval).
    - Verify: `/api/v1/health/live`, Google sign-in, Gmail connect, the Hatchet ingest cron run, SSE chat streaming, and that `ALLOWED_HOSTS` and the origins accept the LAN and tailnet hostnames.
23. **Flip.**
    - Do: point the edge-gw route for save-ma-money at CT-SMM, and **scale the K8s save-ma-money workers to 0 in the same window**, so Gmail is never polled twice.
    - Rollback: route back and scale K8s up.
24. **Soak for 3 days:** drift check green, no alerts, S1 to S4 rehearsed on this app.

### P3. Piggies preprod
25–28. **Skipped.** Preprod is out of scope. Leave the existing K8s preprod namespace as-is until P5. Piggies Compose contract and `deploy.yml` land with P4, not here.

### P4. Piggies prod (single window)
29. **Prerequisites.**
    - The C2, C5 and C6 decisions are applied.
    - `.papita/compose.yaml`, the prod overlay (`ENVIRONMENT`, `ALLOWED_HOSTS`) and `deploy.yml` are merged.
    - The window is announced. Sessions live in Redis and Redis moves, so every user signs in again once.
30. **Pre-flight.**
    - A fresh CT-PG backup, with the WAL archive verified.
    - Disable Argo auto-sync on the prod app so it cannot fight the change.
    - Record the live image digests.
    - Pause releases.
31. **Deploy Compose prod with the live digests.** Migrate is a no-op at the same version. Smoke directly against the guest's LAN address with the expected `Host` header, bypassing the edge.
32. **Hatchet worker handover:** start the Compose workers, confirm they register, then scale the K8s orchestrator workers to 0 within minutes.
33. **Flip the edge-gw upstream** from the K8s ingress to the prod `frontend`.
    - Verify: smoke through CloudFront, plus 1 hour of watching error rate, p95 against baseline, Cognito login, receipt upload and Hatchet throughput.
34. **Rollback**, available until P5 destroys anything: flip the upstream back (the K8s frontend and backend stay scaled up for 24 hours), scale the K8s workers up, and stop the Compose workers.
35. **Prove the pipeline** with the first real release, a patch, through `release`, then `deploy.yml`, then compose-sync and smoke (S1).

### P5. Soak and retire K8s
36. **Soak for 7 to 14 days.** K8s app deployments go to 0, then the K8s VMs are powered off but not destroyed. Run the drift check, a restore drill, and a failover drill.
37. **Retire, each as its own approved PR or apply.**
    - Piggies: remove `deploy/helm/`, `argo-prod-deploy.yml`, `papita-helm.yml`, `deploy/preprod/tailscale-https-gw.yaml`, `deploy/edge/public-rate-limit.yaml` and `.papita/helm.yaml`. Then run `papita versions set` (D2).
    - save-ma-money: remove `deploy/helm/`.
    - Hub:
      - Delete the Argo apps, then ESO and its IAM user.
      - `terraform destroy` `stacks/k8s-ha` and CT-SYNC, each as a separate plan, shown and approved.
      - Snapshot and then remove the `k8s-csi` dataset (it has no export of its own; K8s reaches it through the root export) and the unused `oci-images` dataset and export.
      - Clean up the Tailscale tags.
      - Remove the `ARGOCD_*` secrets, the runner label and the `helm.clients.registry.yaml` entries.
      - Drop the K8s scrape configs.
38. **Post-migration.**
    - Compare metrics with the baseline, and update `ARCHITECTURE.md` and the integrator docs.
    - Schedule NAS tier 1 (the internal CMR pool through `zfs send/recv`) and tier 2 (the second box, PBS, Postgres PITR replica) in their own windows. They must never overlap a cutover window.

## Decisions (locked)
- **CD engine:** push model. The GitHub Environment gate runs first, then the self-hosted runner (CT-RUNNER) runs `reusable-compose-sync.yml`, which reaches the guest over SSH with a ForceCommand reconcile. The reconcile runs migrate, then `up --wait`, then smoke, and rolls back on failure.
- **Helm/Argo:** stays as `deploy_target=helm` (opt-in). The default for new repos becomes `compose-pve`.
- **Reuse what already exists:** `reusable-gitops-promote.yml` (moves `release/<env>` behind the environment approval), `papita gitops pin` / `check-commit` (these already edit any YAML file, so they work with a Compose image pins file), and `reusable-http-smoke.yml`.
- **Hatchet off K8s (2026-12-16, section 17):**
  - Piggies preprod is out of scope. Ignore the `PIGGIES_PREPROD` tenant.
  - prod tenants share CT-HATCHET behind Caddy TLS with a DNS-01 certificate.
  - The `papita.jobs.hatchet` plaintext rule for Compose service names is deferred to the P0 compose-pve work; the branch `feat/save-ma-money-extensions` stays as is.
- **Cluster membership (2026-12-16, sections 14.1 and 16.2):** node-2 stays as a 4th node. The nightly partial shutdown therefore keeps a core pair awake (G0 redone for 4 nodes), and it stays suspended until G0 passes.

```mermaid
flowchart LR
  release[release.yml tag] --> resolve[resolve digests]
  resolve --> promote["reusable-gitops-promote (release/env + approval)"]
  promote --> sync["reusable-compose-sync on CT-RUNNER"]
  sync -->|"ssh ForceCommand, bundle on stdin"| reconcile["papita-compose-reconcile on app guest"]
  reconcile --> smoke[reusable-http-smoke]
  contract[".papita/compose.yaml"] --> check[reusable-compose-check in CI]
  contract --> hub["hub-snippets: registry, Caddy route, SSM paths"]
```

## 1. Contract: `.papita/compose.yaml`
- Add a JSON Schema at `schemas/compose-contract.schema.json` and a matching Pydantic model in a new `packages/python/papita-platform/src/papita/cli/compose.py`.
- Fields:
  - `client_id`, `target: compose-pve`, and `project` (the Compose project name).
  - `files` (base files) plus `envs.<env>.overlay` and `envs.<env>.pins` (for example `deploy/compose/images.prod.yaml`).
  - `images.<svc>.repository` and `migrate.service`.
  - `ingress[]`: service, port, host placeholder, and `exposure: public|tailnet`. The hub uses this to generate edge-gw Caddy routes.
  - `secrets[]`: logical name to file target under `/run/secrets`. The hub maps these to SSM paths for `papita-ssm-sync`.
  - `wait_timeout`.
  - Optional `envs.<env>.guests[]`, defaulting to one guest, so the 2x LXC active/active option (caveat C2) does not need a breaking schema change later.
  - Optional `registry_prefix` (for example `ghcr.io/<owner>/`) for the guest-side image policy.
  - Optional `envs.<env>.power: core|daytime|on-demand` (default `daytime`). The hub derives placement, `onboot`, startup order and alert silences from it, and the nightly power controller reads it from the registry (section 16). `compose check` then requires `restart: unless-stopped` on long-running services and a `stop_grace_period` on worker services.
- Generic on purpose: every app-specific value lives in the contract, and the workflows and reconcile script only read it.

## 2. CLI (`papita compose ...`) in [main.py](../../packages/python/papita-platform/src/papita/cli/main.py)
- **`compose check`:** runs static invariants on the merged base, overlay and pins:
  - explicit numeric non-root `user` (`UID > 0`, for example `10001` on Python/Node images or `101` on `nginxinc/nginx-unprivileged`), `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`;
  - no `privileged`, no host network or PID namespace, no `docker.sock` mount, no `extra_hosts: host-gateway` outside local dev;
  - memory limits set, and a healthcheck on every long-running service (HTTP probe for web/API, `redis-cli ping` for Redis, Hatchet worker health server `:8001` for orchestrator workers);
  - every image pinned by digest in the env pins file;
  - published ports bound to `127.0.0.1` or the guest LAN IP only for declared `ingress` entries.
- **`compose render --env <env> --out <dir>`:** writes the merged files, a pinned-image override (`image: repo:tag@digest`, built from the pins), and a `manifest.json` recording the revision and the sha256 of every file. This bundle is the only thing that goes to the guest.
- **`doctor project`:** make `REQUIRED_FILES` in [project.py](../../packages/python/papita-platform/src/papita/cli/project.py) depend on the target, requiring `.papita/compose.yaml` or `.papita/helm.yaml`.
- **`hub-snippets --target compose-pve`:** extend [hub.py](../../packages/python/papita-platform/src/papita/cli/hub.py) to print placeholder snippets for the hub: a compose-clients registry entry, a Caddy route, SSM path prefixes, and the `authorized_keys` ForceCommand line. The current Argo output stays as `--target helm`.
- Add tests next to the existing CLI tests: one fixture per invariant, plus round-trip tests for render and pin.

## 3. Guest-side reconcile: `tools/compose-reconcile/papita-compose-reconcile.sh`
- A Bash script (`set -euo pipefail`, shellcheck-clean), released as a versioned artifact. The hub installs a pinned version on each app guest.
- Accepted commands: `deploy <app> <env> <revision>` (bundle tar on stdin), `status`, `rollback`, and `check`. Anything else is rejected, and the app/env pair must be in an allowlist read from `/etc/papita/compose-apps.d/`. Compose uses one project name per app/env.
- Flow:
  1. Take a per-app/env `flock`, so a second deploy fails fast instead of interleaving.
  2. Verify each file against the manifest sha256s and unpack to `/srv/papita/<app>/<env>/releases/<rev>`.
  3. Re-check the image policy on the guest as defense in depth if the runner is compromised: every image must come from the allowed registry prefix and be digest-pinned, with no `privileged`, host namespaces or socket mounts. This is a small subset of `compose check`, not a trust in the checksum (a checksum only proves the bundle is intact, not where it came from).
  4. Run `docker compose config` to validate, then `pull`.
  5. Run `docker compose run --rm <migrate.service>`. Migrate is kept out of `up --wait` (through a `migrate` profile), because `--wait` treats an exited one-shot service as a failure.
  6. Run `up -d --wait --wait-timeout <wait_timeout> --remove-orphans`.
  7. Swap the `current` symlink and write `deployed.json` (revision, digests, timestamp) for `status` and the drift check.
  8. On a failure in steps 4 to 6, down the app/env project, re-up the previous release from local images, and remove the failed revision. Migrations are never reverted (see the caveats). Rollback uses `previous_revision`, not directory mtime.
  9. Keep the last N releases (default 5), down leftover per-revision Compose projects, and prune unused images beyond them.
  10. `check` reports runtime drift, re-ups stopped stateless services, and does not auto-correct stateful services.
- Tests: bats tests with a fake `docker` shim covering success, migrate failure, wait timeout leading to rollback, bad checksum, a policy violation, a held lock, and a first deploy with no previous release.

## 4. Reusable workflows (human approval required: `.github/workflows/`)
- **`reusable-compose-check.yml`:** runs `papita compose check` for each env, using `permissions: {}`, SHA-pinned `uses:`, and no `secrets: inherit`.
- **`reusable-compose-sync.yml`:**
  - Inputs: `environment`, `app`, `expected-revision`, `runs-on`, and the guest host taken from an environment variable.
  - Secrets: a per-environment SSH deploy key and a pinned `known_hosts` entry.
  - Steps: check out `release/<env>` at the expected revision, then `papita compose render`, then `ssh ... deploy` with the bundle piped in, then `status`.
- **`reusable-compose-drift.yml`** (scheduled, read-only): calls `status` on each guest and fails if `deployed.json` does not match the `release/<env>` head, or if a running container's digest differs from the manifest. This partly replaces Argo's continuous drift detection (see the caveats).
- Callers keep `concurrency: deploy-<env>` with `cancel-in-progress: false`; the guest `flock` is the second line of defense.
- Leave `reusable-argocd-sync.yml` and `reusable-helm-check.yml` unchanged for the helm target.

## 5. Copier template and example
- Add a `deploy_target` question to [copier.yml](../../copier.yml) with choices `compose-pve` (default) and `helm`.
- Gate the existing chart, `.papita/helm.yaml.jinja` and `scripts/vendor-chart.sh` on `helm`.
- New `compose-pve` files:
  - `.papita/compose.yaml.jinja`;
  - `deploy/compose/compose.deploy.yaml.jinja` (hardened defaults: UID 10001, read_only, tmpfs);
  - `deploy/compose/compose.{preprod,prod}.yaml.jinja` and `deploy/compose/images.{preprod,prod}.yaml.jinja`.
- Make the generated `deploy.yml` / `release.yml` callers branch on the target: compose-sync vs argocd-sync, with the pins file chosen per target. CI calls compose-check.
- Regenerate `examples/minimal-app` as compose-pve. Extend the template-drift test to also render a helm variant so both targets stay green.
- Adjust the `_message_after_copy` steps per target.

## 6. Docs, ADR, agent layer
- Add `docs/adr/0015-pve-compose-delivery.md` (Compose on Proxmox guest groups; Helm becomes optional; partly supersedes 0009) and update the ADR index.
- Add `docs/guides/deploy-compose-pve.md`, covering contract, flow, rollback, and the hub hand-off.
- Add `UPGRADING.md` guidance: existing helm repos must pass `-d deploy_target=helm` on `copier update`, otherwise the new default applies.
- Add a `compose` component: rule `.cursor/rules/papita/components/compose.mdc` and skill reference `references/compose.md`. Update `release.mdc` so the "never hand-edit pins" rule also covers `deploy/compose/images.<env>.yaml`.
- Release through `papita release` (a minor bump). Tagging needs explicit approval.

## 7. Adoption: Piggies-VetPharma-Track (replaces deferred Adoption Step 8)
Steps 0 to 5 of `docs/migration/papita-framework-adoption.md` are already on `main` (`papita.core` settings/errors/logging, `papita.web.create_app`, `papita agents`). Step 8 was deferred because `papita-app-lib` lacked Helm features G2 to G5 (StatefulSet, `initContainers`, sync-wave migrate Job, ESO `v1beta1`). Switching Piggies to `deploy_target=compose-pve` removes all four blockers.

### 7.1 Current vs target topology
- **Images (unchanged):**
  - `ghcr.io/<owner>/piggies-vetpharma-track-backend` (UID `10001`, single image with `docker-entrypoint.sh` roles `api`, `migrate`, `orchestrator-heavy`, `orchestrator-realtime`).
  - `ghcr.io/<owner>/piggies-vetpharma-track-frontend` (UID `10001`, Next.js standalone BFF on `:3000`).
- **Prod guest (`PIGGIES_PROD`, QEMU VM per C5, `local-lvm`, 4c / 4 to 6 GiB; one guest per C2):**
  - Compose services: `frontend` (`:3000`, published to guest LAN IP for `edge-gw` only), `api` (`:8000`, internal network only), `redis` (`redis:7-alpine`, internal, ephemeral), `orchestrator-realtime`, `orchestrator-heavy`, and `migrate` (`profiles: ["migrate"]`, run via `docker compose run --rm migrate`).
  - Legacy polling workers (`outbox`, `projector`, `scans`, `receipt-extract`) stay absent; Hatchet workers own those roles.
  - Read-only filesystem adjustments: `frontend` gets `tmpfs: [/tmp, /app/.next/cache]`; `api` and workers get `tmpfs: [/tmp]`.
  - Backing services: external Postgres 18 on `CT-PG` (`piggies` DB, RLS via `piggies_app`), shared Hatchet Lite on `CT-HATCHET` (`hatchet-grpc.<LAB_DOMAIN>:443` over TLS, re-issued token, tenant `PIGGIES_PROD`; section 17.3), AWS S3 `<object-bucket>` (`DOCUMENT_STORE_BACKEND=s3`), Cognito user pool, and optional `barely-ai-agent` (`:8009` Kev, `:8080` FinSentQwen) with `/etc/piggies/ai/finsentqwen-score-head.json` mounted read-only from the bundle.
- **Preprod guest:** out of scope. Do not provision `CT-PREPROD`.
- **Ingress and auth edge:**
  - Prod (`exposure: public`): CloudFront -> AWS IPv6 relay -> Tailscale -> `edge-gw` Caddy (`X-Origin-Verify` check, `caddy-ratelimit` at **180 req/min/client** matching `deploy/edge/public-rate-limit.yaml`, proxy to `frontend:3000`). Next.js BFF keeps owning `/login`, `vp_session` (`httpOnly`, `SameSite=Strict`), and Cognito Hosted UI callbacks.
- **Trusted-host (`B4`) nuance:**
  - `frontend` calls `API_ORIGIN=http://api:8000`, sending `Host: api:8000` (not `piggies-vetpharma-backend`). Set `ENVIRONMENT=prod` and `ALLOWED_HOSTS='["api","api:8000","127.0.0.1"]'` in the prod Compose overlay so `papita.web.create_app` boots cleanly and passes B4.
- **Per-service secret isolation (preserves K8s Secret least privilege):**
  - `papita-ssm-sync` renders separate `0400` files under `/run/papita-secrets/` from `/papita/lab/piggies/<env>/*`:
    - `app.env` -> `migrate`, `api`, `orchestrator-realtime`, `orchestrator-heavy`
    - `cognito-invite.env` (`COGNITO_ADMIN_*`) -> **`orchestrator-realtime` only** (never `api` or `frontend`)
    - `oauth-state.env` (`OAUTH_STATE_SECRET`) -> **`frontend` only**
    - `hatchet.env` (`HATCHET_CLIENT_TOKEN`) -> `api`, `orchestrator-realtime`, `orchestrator-heavy`
    - `barely-ai.env` -> `api`, `orchestrator-realtime`, `orchestrator-heavy`
- **Firewall (`pve-firewall` on `PIGGIES_PROD`):**
  - Ingress: TCP `3000` from `edge-gw` IPs only; TCP `22` from `CT-RUNNER`; TCP `9100`/`8080` metrics from `CT-MON`.
  - Egress: TCP `5432` to `CT-PG`, TCP `443` to `CT-HATCHET` (Caddy TLS; the engine listens on loopback only), TCP `8009,8080` to `barely-ai-agent`, TCP `443` to public internet (Cognito, OAuth, S3) with RFC1918/tailnet blocked.

### 7.2 Repo changes and cutover steps
1. Complete D10 hygiene while writing the new files: `.papita/compose.yaml` and `deploy/compose/` use placeholders/env-injected hosts rather than hardcoded private IPs, pool IDs or tailnet names, unblocking `papita doctor secrets`.
2. Add `.papita/compose.yaml`, `deploy/compose/compose.deploy.yaml`, `deploy/compose/compose.prod.yaml`, and `deploy/compose/images.prod.yaml`. Preprod overlays are out of scope.
3. Update `ci.yml` to run `reusable-compose-check.yml` alongside `papita-helm.yml` during the transition.
4. Add `.github/workflows/deploy.yml` (resolve -> `reusable-gitops-promote` -> `reusable-compose-sync` -> `reusable-http-smoke`) and update `docker-release.yml` handoff; keep `argo-prod-deploy.yml` and `papita-helm.yml` until P5 retirement.
5. Leave `deploy/scripts/deploy-preprod.sh`, `.cursor/skills/preprod-deploy`, and `sync-barely-ai-preprod.sh` unchanged. Preprod tooling is out of scope.
6. Align versions (`D2`: `papita versions set`) once `Chart.yaml` is retired in P5, add `compose` to `.papita/project.toml`, and run `papita agents sync` (human approval required for `deploy/`, `.papita/`, `.github/workflows/`, `agents.lock.json`).

## 8. Adoption: save-ma-money (Compose-native consolidation)
`save-ma-money` already builds two production images in `.github/workflows/docker-release.yml` (`ghcr.io/<owner>/save-ma-money-backend` and `ghcr.io/<owner>/save-ma-money-web`) and runs its full local B0 stack on root `compose.yaml`. Note: `.cursor/rules/gen-custom/project_structure.mdc` still references older `save-ma-money-api` naming; `.papita/compose.yaml` must target `save-ma-money-backend` and `save-ma-money-web` (and update the stale rule doc in the same PPT PR).

### 8.1 Current vs target topology
- **Images (unchanged):**
  - `ghcr.io/<owner>/save-ma-money-backend` (Python 3.14-slim, UID `10001`, `pip` stripped for Trivy, healthcheck `/api/v1/health/live`). Runs `uvicorn papita_txnsapi.main:app` (single worker), `alembic -c /app/alembic.ini upgrade head`, and `python -m backend.domains.ingestion.cli --orchestrator --skip-env-file`.
  - `ghcr.io/<owner>/save-ma-money-web` (`nginxinc/nginx-unprivileged:1.31.7-alpine`, UID `101`, `:8080`, SPA static files + `/api` reverse proxy to `api:8000`, SSE unbuffered on `/api/v1/ai/chat/stream`).
- **App guest (`CT-SMM`, `local-lvm`, 2c / 2 GiB):**
  - Compose services (via `deploy/compose/compose.deploy.yaml` overlay instead of local dev defaults):
    - `web` (`:8080` published to guest LAN IP for `edge-gw`, `read_only: true`, `tmpfs: [/tmp]`).
    - `api` (`:8000` internal only, `DEBUG=false`, `DOCS_ENABLED=false`, `AUTH_COOKIE_SECURE=true`, `read_only: true`, `tmpfs: [/tmp]`, `extra_hosts` removed).
    - `redis` (`redis:7-alpine` with `./deploy/redis/redis.conf`, internal only, ephemeral cache/rate-limit/idempotency).
    - `ingestor-orchestrator` (connects to shared `CT-HATCHET` at `hatchet-grpc.<LAB_DOMAIN>:443` with `HATCHET_CLIENT_TLS_STRATEGY=tls` and a re-issued `SMA_PROD` token; cron limited to awake hours in UTC per section 17.4; enable HTTP healthcheck on the Hatchet worker health port instead of `healthcheck: disable: true`).
    - `migrate` (`profiles: ["migrate"]`, runs `alembic -c /app/alembic.ini upgrade head`).
  - Dropped in the prod overlay: local `postgres-db`, `hatchet-postgres`, `hatchet-lite`, `hatchet-token`, legacy polling `ingestor`, and local `ai-agent` CLI sidecar (the Qwen finance model is wired in P2: `QWEN_FINANCE_BASE_URL` points at `barely-ai-agent` over the LAN).
- **Database resolution (resolves the `MISC-CORE-RECOVERY.md` open question):**
  - Host `save-ma-money`'s `papita_transactions` database on `CT-PG` (dedicated role and DB, `alembic upgrade head` creates schema `papita_transactions`). That gives `save-ma-money` the same Tier-2 WAL-to-S3 PITR and streaming replica protection without running Postgres on USB NFS or inside the disposable app LXC.
- **Ingress and `Host` header difference (critical):**
  - `exposure: tailnet` (LAN + Tailscale only via `edge-gw` TLS; never exposed on CloudFront/AWS relay).
  - Unlike Piggies' Next.js BFF, `modules/web/nginx.conf` sets `proxy_set_header Host $http_host;` on `/api/`. With `DEBUG=false`, `papita_txnsapi` enforces `ALLOWED_HOSTS` (`TrustedHostMiddleware`), so `ALLOWED_HOSTS` **must** include the external `<LAB_DOMAIN>` and `<tailnet>` hostnames as well as `api` and `127.0.0.1`, and `ALLOWED_ORIGINS` must match the HTTPS origin.
- **Per-service secrets (`/run/papita-secrets/` via `papita-ssm-sync`):**
  - `backend.env` (`DATABASE_URL`, `JWT_SECRET_KEY`) -> `migrate`, `api`, `ingestor-orchestrator`
  - `google.env` (`GOOGLE_OAUTH_*`, `GMAIL_TOKEN_ENCRYPTION_KEY`) -> `api`, `ingestor-orchestrator`
  - `hatchet.env` (`HATCHET_CLIENT_TOKEN`) -> `ingestor-orchestrator`
- **Firewall (`pve-firewall` on `CT-SMM`):**
  - Ingress: TCP `8080` from `edge-gw` IPs only; TCP `22` from `CT-RUNNER`; metrics from `CT-MON`.
  - Egress: TCP `5432` to `CT-PG`, TCP `443` to `CT-HATCHET` (Caddy TLS), TCP `8080` to `barely-ai-agent` (Qwen finance model), and **TCP `443` to public internet** (required for Google OAuth sign-in and Gmail API polling, correcting the over-restrictive comment in `deploy/helm/save-ma-money/values.yaml`), with RFC1918/tailnet otherwise blocked.

### 8.2 Repo changes and cutover steps
1. File a PPT child/program issue (`ops/PPT-NNN: [infra] Adopt papita Compose-PVE delivery contract`) and pair code changes with `.strata/` updates (`strata` strict mode).
2. Add `.papita/compose.yaml` (standalone deploy Compose file `deploy/compose/compose.deploy.yaml` + one env overlay `compose.prod.yaml` + `images.prod.yaml`, leaving root `compose.yaml` untouched as the local B0 developer stack). save-ma-money has one guest and no preprod guest, so releases go straight to prod behind the environment approval.
3. Add SHA-pinned callers: `compose-check` in CI (installing pinned `papita-platform` CLI) and `.github/workflows/deploy.yml` triggered after `docker-release.yml` tag publish (`resolve` -> `reusable-gitops-promote` -> `reusable-compose-sync` -> `reusable-http-smoke` against `/api/v1/health/live` and `/`).
4. Migrate any existing `save-ma-money` Postgres data via `pg_dump`/`pg_restore` into `CT-PG` before P2 cutover; retire `deploy/helm/save-ma-money/` in P5 and refresh `.cursor/rules/gen-custom/project_structure.mdc`.

## 9. Hub hand-off (papita-terraform-proxmox-lab; separate plan)
- This plan only consumes these pieces: `connectors/compose.clients.registry.yaml` plus schema (generated from `hub-snippets`), app-guest provisioning, installing the reconcile script and `papita-ssm-sync`, edge-gw Caddy routes from `ingress[]`, and ForceCommand keys. Nothing here applies infrastructure.

## 10. Scenarios
Each scenario names its trigger, what happens, the expected result, and the plan piece it exercises. These become acceptance tests (bats or workflow dry-runs) or runbook entries in `docs/guides/deploy-compose-pve.md`.

### Delivery scenarios
- **S1. Normal release, prod.**
  - Trigger: a `vX.Y.Z` tag. `release.yml` resolves digests, promote pins `deploy/compose/images.prod.yaml` on `release/prod` behind the `prod` environment approval, compose-sync deploys, smoke passes.
  - Expected: no image is rebuilt and prod runs the exact resolved digests. Pieces: sections 2, 3 and 4.
- **S2. Migration fails.**
  - Trigger: step 5 of the reconcile exits non-zero. No service is recreated, `current` keeps pointing at the old release, the workflow fails, and smoke is skipped.
  - Expected: no downtime, though the database may be partly migrated if the migration is not transactional. Alembic on PostgreSQL runs each migration in a transaction by default; anything non-transactional (for example `CREATE INDEX CONCURRENTLY`) needs a manual review step.
- **S3. Bad image (crash loop or failing healthcheck).**
  - Trigger: `up --wait` times out. The reconcile re-ups the previous release from local images and reports a failure.
  - Expected: the outage is roughly `wait_timeout` plus the recreate time for the affected services. The new schema stays in place, so the previous code must tolerate it (expand/contract rule).
- **S4. Operator rollback to an older tag.**
  - Trigger: `deploy.yml` dispatched with an older tag. The digests resolve, promote re-pins, and the reconcile finds the images still cached locally (they are within the last N releases), so the pull is skipped.
  - Expected: completes in under a minute without a pull. Fails closed if the older code is incompatible with the newer schema, which is what the expand/contract rule exists to prevent.
- **S5. Two deploys race (a rollback during a pending release).**
  - Trigger: two dispatches for the same env. Workflow concurrency serializes them, and the guest `flock` rejects any overlap that slips through.
  - Expected: no interleaving, and the last promote wins on `release/<env>`.

### Failure scenarios
- **S6. PVE node loss while hosting `PIGGIES_PROD`.**
  - Trigger: the node goes down. App guests sit on node-local `local-lvm` (section 14.2), so PVE HA can only restart them in place once the node returns; it cannot move them. Recovery on another node means the hub provisions a replacement guest and the reconcile redeploys the current `release/<env>` bundle; on boot `papita-ssm-sync` fills `/run/papita-secrets` first (systemd ordering) and the Compose services start under `restart: unless-stopped`.
  - Expected: a full app outage until the node returns or the replacement guest is up (time to measure in the planned failover drill). An app guest kept on `truenas-nfs-main` instead would get an HA restart on a surviving node in minutes, at the cost of NFS I/O on the USB pool (section 14.3a). Today K8s is not better in practice: the workers have `max_relocate=0` and cannot share a node, so a worker loss already halves capacity. Mitigation if this is not acceptable: the 2x LXC active/active option (caveat C2).
- **S7. Active edge-gw fails.**
  - Trigger: Keepalived moves the LAN VIP to edge-b. On the tailnet side the AWS relay targets one tailnet identity, which has no VIP.
  - Expected: LAN and tailnet clients recover in seconds. Public traffic recovers only if the relay can fail over (caveat C6).
- **S8. AWS SSM unreachable at guest boot.**
  - Trigger: a WAN or AWS outage. `papita-ssm-sync` falls back to the age-encrypted local cache.
  - Expected: the guest boots with the last known secrets and a stale-cache alert fires. With no cache (a first boot), the guest fails closed and does not start containers with empty secrets.
- **S9. CT-RUNNER runner down.**
  - Trigger: the runner LXC is stopped or broken. Deploys queue or fail; running apps are unaffected because nothing runtime-critical depends on the runner.
  - Expected: prod has no laptop path (guardrail), so the fix is restoring CT-RUNNER from its vzdump backup.

### Operations scenarios
- **S10. Manual drift (someone runs `docker compose up` on a guest).**
  - Trigger: an out-of-band change. The scheduled `reusable-compose-drift.yml` flags a digest or revision mismatch, and re-running deploy for the pinned revision repairs it.
  - Expected: drift is detected within the schedule interval, not continuously (caveat C1).
- **S11. Secret rotation.**
  - Trigger: the SSM parameter is updated. `papita-ssm-sync` runs on a timer, or through the reconcile `status` hook, rewrites the tmpfs file, and restarts only the services that mount that secret.
  - Expected: no image change and no promote. Pieces: `secrets[]` in the contract (section 1) and the hub's ssm-sync config.
- **S12. Guest stopped.**
  - Trigger: deploying to a stopped guest. compose-sync fails fast with a clear "guest unreachable" error. Starting guests is a PVE write action, so it stays human-gated and is not automated here.
- **S13. Onboarding a third app (the extensibility test).**
  - Steps: `copier copy` with `deploy_target=compose-pve`, then `papita hub-snippets --target compose-pve`, then a hub PR (registry entry, guest, Caddy route, SSM paths), then the first gated deploy.
  - Expected: no change to the framework or the hub code, only data. If anything app-specific needs code, the contract is missing a field.
- **S14. An existing helm consumer runs `copier update`.**
  - Trigger: an answers file without `deploy_target`. Copier asks the new question with the `compose-pve` default.
  - Expected: `UPGRADING.md` tells the consumer to pass `-d deploy_target=helm`. The template-drift helm render keeps that path green.

## 11. Performance and capacity evaluation
The cluster RAM figures are the audited budget from the RFC (81.16 GiB usable). Everything marked as an estimate needs a before-and-after measurement (see "How to measure" at the end of this section).

### Memory (allocated, from the RFC)
- The K8s control plane, two workers and the sync runner hold 45 GiB. The target edge-gw pair, the orchestrator and the app guests hold 12.5 GiB (3.5 GiB edge and orchestrator, 9 GiB apps). That is 32.5 GiB reclaimed.
- Unallocated headroom grows from about 22 GiB to about 55 GiB. Every guest becomes small enough (2 to 6 GiB) to relocate under PVE HA, which the 20 GiB workers could not.
- Per-guest overhead: about 80 MiB for a Debian LXC plus dockerd, and about 30 to 50 MiB more for node-exporter and cAdvisor. Across 5 guests that is roughly 0.6 to 0.7 GiB, against about 1 to 3 GiB for the Argo pods alone today.

### CPU (estimate)
- Removed idle consumers: etcd, kube-apiserver, the controller manager and scheduler, kubelet and kube-proxy on 3 VMs, Flannel, MetalLB speakers, ingress-nginx, Envoy Gateway, cert-manager, ESO and the Argo controllers.
- Expect a lower and flatter per-node idle CPU, with fewer periodic etcd fsync spikes on node-1's local-lvm.
- The added load is small: dockerd per guest plus a Caddy pair.

### Request latency
```mermaid
flowchart LR
  subgraph current [Current path]
    cf1[CloudFront] --> relay1[IPv6 relay] --> ts1[Tailscale] --> socat[tailscale-public-gw pod] --> envoy[Envoy or ingress-nginx] --> kproxy[kube-proxy iptables] --> vxlan[Flannel VXLAN] --> pod[app pod]
  end
  subgraph target [Target path]
    cf2[CloudFront] --> relay2[IPv6 relay] --> ts2[Tailscale on edge-gw] --> caddy[Caddy] --> lan[LAN bridge to guest port] --> ctr[app container]
  end
```
- Removed hops: the socat pod, one L7 proxy, the kube-proxy DNAT, and the VXLAN encapsulation (50 bytes per packet, MTU 1450, so less fragmentation risk on the tailnet path).
- The WAN legs (CloudFront to the relay, and the relay to the tailnet over a direct or DERP path) dominate and do not change. Estimate: p50 improves by single-digit milliseconds. The bigger gain is p99 and fewer failure points, because there is one proxy to tune instead of three.
- Docker's `userland-proxy` adds a hop on published ports. Disable it (`"userland-proxy": false`) so iptables DNAT handles it directly.

### Throughput and scaling
- There is no HPA. Scaling is vertical (PVE live resize of LXC memory and CPU) or a manual replica count in the overlay. That is acceptable for current traffic, but it is a regression in elasticity, not in performance.
- Workers (Hatchet consumers) scale with `deploy.replicas` in the env overlay, which needs a promote.

### Deploy and rollback time (estimate)
- Today: an Argo sync with hooks, a 40-minute timeout ceiling, plus CT-SYNC handoffs.
- Target: the pull dominates the first deploy. Then migrate, then `up --wait` for the healthcheck interval multiplied by the retries. Expect about 1 to 3 minutes per env.
- Rollback with cached images: under a minute (S4).
- Regression to watch: no shared image cache, so every guest pulls its own layers from GHCR. Mitigation if it matters: keep base images shared across the app images, or add a pull-through cache later.

### Availability (estimate)
- Per deploy: `up -d` recreates the changed services, so expect a few seconds of 502s per changed service (no rolling update). Mitigation: Caddy `lb_try_duration` and `lb_try_interval` retries hide short gaps. Use blue/green (caveat C3) only if that is not enough.
- Per node failure: a full outage until the node returns or a replacement guest is deployed (S6), compared with "maybe zero" on K8s. In practice K8s also suffered, because of the worker pinning. C2 (2x active/active) is the mitigation.

### Storage I/O
- The main pool is on external USB enclosures with 2.5-inch, probably SMR, drives (section 14.3a). Random IOPS and fsync latency are the binding limits for every NAS-backed guest. Until tier 1 lands, keep Docker layers and stateless app guests on node `local-lvm`, not on NFS. Today CT-MON and CT-RUNNER have their root disks on the NFS root export; move CT-RUNNER (the runner, which builds images) to `local-lvm` in NAS tier 0.
- Any app guest left on `truenas-nfs-main` for HA extracts image layers over NFS on those drives, so first pulls are much slower than on local-lvm.
- Postgres stays on CT-PG, so the database I/O path does not change.
- Redis is in-memory, with AOF only if configured. Keep Redis persistence off, or on a small volume, so heavy fsyncs do not go to NFS.

### How to measure (capture the baseline before cutover)
- PVE node CPU and memory through the RRD API or `pve_get_node_status` (a read-only MCP tool), over 7 days before and 7 days after.
- Latency: `curl -w '%{time_connect} %{time_starttransfer} %{time_total}'` through the CloudFront URL, 500 samples, reporting p50, p95 and p99 before and after. Compare the Caddy `http_request_duration` histogram with the Envoy and nginx metrics.
- Deploy duration: GitHub Actions job timings for 10 prod deploys on each path after cutover, plus save-ma-money deploys during P2.
- Failover: a planned shutdown of the node hosting `PIGGIES_PROD` during the soak, timing first failure to first passing smoke.

## 12. Architecture caveats
Each caveat lists its mitigation and where that mitigation lives in this plan.

### Delivery and operations
- **C1. Push is not GitOps.**
  - Problem: there is no continuous reconcile, so drift persists until the next deploy or the drift check runs.
  - Mitigation: `reusable-compose-drift.yml` on a schedule. `release/<env>` stays the source of truth, and any deploy reconverges.
  - Accepted trade-off: detection is not self-healing.
- **C2. Single-guest blast radius.**
  - Problem: one Compose guest per env means a guest or node failure is a full outage (S6).
  - Option: run `PIGGIES_PROD` as 2x LXC behind Caddy upstream health checks. This needs a stateless API and BFF (sessions in Redis or Postgres, not in memory), a shared Redis outside both guests, and workers that tolerate duplicate consumers (Hatchet already handles that).
  - Decision (2026-12-16): one guest at P4. The optional `guests[]` field ships with the P0 contract so the 2x option stays a non-breaking change.
- **C3. No rolling or zero-downtime updates.**
  - Problem: `up -d` recreates containers in place.
  - Options: Caddy retries (default), or blue/green (two Compose projects, `<project>-blue` and `<project>-green`, with Caddy's upstream switched after the health check). Blue/green doubles RAM during deploys and complicates the reconcile, so it is out of scope for v1. Leave room for it in the reconcile command set.
- **C4. Migrations are forward-only.**
  - Problem: rollback never reverts the schema.
  - Mitigation: an expand/contract rule written into the framework guide and the compose component rule. A destructive migration ships one release after the code that stops using the column. Alembic downgrade is not run automatically.

### Security and isolation
- **C5. Docker in an unprivileged LXC.**
  - Problem: it needs `nesting=1,keyctl=1`, it shares the host kernel, and runc and AppArmor security updates have broken Docker-in-LXC on Proxmox before.
  - Mitigation: pin the Docker and containerd versions on the guests, test PVE and runc upgrades on `CT-SMM` first, and keep `apparmor` profiles default.
  - Alternative for prod: a QEMU VM (about 300 to 500 MiB more overhead) for full kernel isolation.
  - Decision (2026-12-16): `PIGGIES_PROD` is a QEMU VM; `CT-SMM` stays an unprivileged LXC with the mitigations above.
- **C9. Isolation is coarser in some places and stronger in others.**
  - pve-firewall enforces L3/L4 between guests, which is an upgrade over today, where Flannel never enforced NetworkPolicy.
  - Inside one guest, though, Compose networks are the only boundary between services.
  - Mitigation: separate Compose networks (`edge`, `internal`), with only the ingress services on `edge`, and published ports bound to the guest LAN IP with firewall source restricted to the edge-gw IPs.
- **C10. The SSH ForceCommand trust boundary.**
  - Problem: a compromised CT-RUNNER can push any bundle the guest accepts.
  - Mitigation: the guest-side image policy re-check (reconcile step 3), per-env keys, `restrict` and `from=` options on `authorized_keys`, and a ForceCommand that only accepts `deploy`, `status`, `rollback` and `check`.
  - Optional later: cosign signature verification on the guest, if `reusable-container-publish.yml` signs images.
- **C11. New secret surfaces.**
  - Each guest needs a GHCR read-only pull token, and edge-gw needs Route53 credentials for DNS-01.
  - The AWS Free plan has no OIDC roles, so the Route53 credential is a long-lived access key, scoped to the zone, with a rotation runbook.
  - Both come through `papita-ssm-sync`, never through the bundle.

### Edge and network
- **C6. Tailnet has no VIP for edge-gw.**
  - Problem: Keepalived covers the LAN, but the AWS relay dials one tailnet identity.
  - Options:
    - (a) Keep a single active Tailscale identity on whichever node holds the VIP. This needs persistent tailscaled state moved on failover, which is slow and fragile.
    - (b) Give the relay a list of two upstreams with health checks. This changes the relay config, which contradicts the RFC's "0 changes on AWS".
    - (c) Accept tailnet failover by manual retag.
  - Decision (2026-12-16): (b), as a small relay config change done in the hub plan. Keep the tag name (`tag:k8s-public-gw`, renamed later) so the ACLs do not change on cutover day.
- **C12. Observability rewrite.**
  - Problem: kube-state-metrics, kubelet and cAdvisor-through-the-apiserver scrapes go away.
  - Mitigation: rewrite the CT-MON scrape configs, dashboards and alerts for node-exporter, cAdvisor per guest, Caddy, Hatchet, and the reconcile's `deployed.json` (exported as a textfile metric: revision and timestamp). Alerts for "pod not ready" become "container unhealthy" and "Compose service missing".

### Framework and adoption
- **C7. Hatchet becomes a shared service.**
  - Problem: both apps' workers connect to one orchestrator LXC.
  - Needs: a separate Hatchet tenant and token per app and env, set in each app's `secrets[]`. Orchestrator downtime affects both apps' background work but not their request paths. Behavior outside K8s is covered by C17 and section 17.
- **C17. Hatchet outside K8s.**
  - Problem: today's workers rely on in-cluster DNS and plaintext gRPC (`TLS_STRATEGY=none` to `*.svc.cluster.local:7070`). On Compose they cross the LAN, the tokens carry stale addresses, and day-only or on-demand guests leave crons firing at an engine with no workers.
  - Mitigation: TLS through Caddy on CT-HATCHET and re-issued tokens (17.3); engine placement per tenant so sleeping environments stop their crons (17.4); grace periods matched to task timeouts (17.5).
- **C8. Two delivery targets to maintain.**
  - Problem: the helm target can rot.
  - Mitigation: template-drift renders both targets in CI. Deprecating helm is a later decision.
  - Note: `compose-pve` is SSH plus Compose underneath, so the same contract could target any Docker host later. Keep PVE specifics in the hub.
- **C13. save-ma-money is not a framework repo.**
  - It uses its own PPT conventions, lint rules and `.strata` memory. It consumes only the CLI (a pinned pip install in CI) and the reusable workflows.
  - Risk: a framework release can break it through workflow input changes. Mitigation: SHA pins and the `UPGRADING.md` discipline.
- **C15. The NAS is the single point of failure under all HA.**
  - Problem: PVE HA only protects against node loss. A NAS outage takes down every HA guest at once, and today the backups share that pool.
  - Mitigation: section 14 (snapshots, off-box and off-site copies, stateless app guests on `local-lvm`, a Postgres replica off the NAS). Accept that a full NAS loss is a restore event measured in hours until tier 2 exists.
- **C16. The shared storage runs on external USB disks.**
  - Problem: a USB reset or a bumped cable can suspend the pool and hang every NFS-backed guest on every node at once. SMR resilvers over USB are long single-copy windows, and SMART visibility through the bridges is partial.
  - Mitigation: the interim USB topology and alerting from section 14.3a (P-1 gate); stateless guests and Docker layers on `local-lvm`; a NAS-independent Postgres replica; then tier 1 (an internal CMR pool through `zfs send/recv`).
  - Placement rule until tier 1 is done: nothing I/O-heavy moves onto the NAS as part of this migration.
- **C14. AWS Free plan expiry (2027-04).**
  - This is outside this plan, but the edge path depends on it. Nothing here deepens the AWS coupling.

## 13. Cutover sequence and go/no-go
```mermaid
flowchart LR
  pm1["P-1 stabilize cluster and NAS"] --> p0["P0 framework release"]
  p0 --> p1["P1 hub: guests, edge-gw, ssm-sync"]
  p1 --> p2["P2 save-ma-money on Compose"]
  p2 --> p4["P4 Piggies prod cutover"]
  p4 --> p5["P5 soak, then retire K8s"]
```
- **P-1:** stabilize the cluster and the NAS (sections 14.1 and 14.3, tier 0). The migration moves more guests onto NFS and adds image pulls, so the storage layer must be sound first. Framework work (P0) can run in parallel, but no hub guest is created until this gate passes.
  - Go: all 4 nodes online, no HA service in `error`, periodic snapshots running, one off-box copy verified by a restore, and the cable on `sdb` replaced.
  - Also required: USB topology fixed (each mirror half on its own controller, no hubs), USB drop alerting live, and a `pg_test_fsync` baseline recorded for CT-PG.
- **P0:** framework release, with the baseline metrics from section 11 captured.
  - Go: all tests green, and both template targets render.
- **P1 (hub plan):** guests, edge-gw pair, firewall groups and ssm-sync, running alongside K8s on spare RAM (about 22 GiB free).
  - Go: S7 and S8 pass on the spike guest or `CT-SMM`.
- **P2:** save-ma-money first, because it has the lowest traffic and already runs on Compose.
  - Go: S1 to S4 pass, and drift check is green for 3 days.
- **P3:** skipped. Piggies preprod is out of scope.
- **P4:** Piggies prod, flipped by changing the Caddy and relay upstream. The K8s ingress stays warm so the flip back takes minutes.
  - No-go triggers: smoke failures, p95 latency over baseline plus 25%, or a failed migration.
- **P5:** a 7 to 14 day soak with the K8s VMs powered off but not destroyed. Then retire `stacks/k8s-ha`, CT-SYNC and the Piggies Helm workflows. Each destroy is a separate human-approved `terraform destroy`.

## 14. TrueNAS resilience hardening
This section lives in papita-proxmox-lab (runbooks, MCP, setup scripts) and the hub (backup jobs in Terraform), not in the framework. It is part of this plan because every highly available guest, old or new, stands on this NAS.

### 14.1 Live findings (read-only MCP check, 2026-12-16; re-verified about 21:50 UTC)
- **Cluster:**
  - Four members, 1 vote each, plus the QDevice (Net, LMS, connected). node-2 rejoined at 21:28 UTC on 2026-12-16 and stays a 4th node. At that moment corosync showed it offline on its ring0 address, TrueNAS saw its NFS session from a different LAN address, and `apt-get update` failed. Re-checked 2026-12-17 at about 00:36 UTC: all 4 nodes are online, and node-2's NFS session comes from its ring0 address. `apt-get update`, its WoL MAC, and its HA affinity are still open (step 1).
  - QDevice votes are not visible over REST. Because node-2 joined while the QDevice was configured, its votes may still reflect the 3-node layout; confirm with `pvecm status` (step 5b).
  - Earlier today node-3 had been offline since 2026-12-15 04:00 UTC (a missed wake); the operator brought it back and `vm:W1` is running again.
  - Proxmox nodes report UTC (HA and task timestamps match UTC).
- **HA:** `shutdown_policy=freeze`; all six resources `started` (`ct:PG`, `ct:MON`, `ct:SYNC`, `vm:CP` on node-1; `vm:W1` on node-3; `vm:W2` on node-4). Earlier today `ct:PG` was in `error` and `vm:CP` was stuck in `migrate` (about 25 aborted migrations to node-4) until it was started on node-1. No affinity rule includes node-2. `ct:RUNNER` (the runner) is not HA-managed.
- **Guests and disks:**
  - K8s is one control-plane VM with stacked etcd (vm:CP on node-1) plus two workers (vm:W1 on node-3, vm:W2 on node-4). Their OS disks are on node-local `local-lvm` (cloud-init on NFS), so HA can only restart them in place.
  - CT-MON, CT-RUNNER and CT-SYNC have their root disks on `truenas-nfs-main` (the pool's root export). CT-PG's config is unreadable by the MCP token (403 on `/vms/<pg-ct>`).
  - Guest IPs do not follow the VMID (for example CT-RUNNER is on a different subnet), so CT-HATCHET does not collide with the NAS address.
- **NAS hardware:** TrueNAS SCALE 25.04.2.6 on a consumer Z97 board, i7-4790K, 16 GiB of non-ECC RAM, one box. True TrueNAS HA (dual controllers) needs Enterprise hardware, so "HA" here means resilience plus fast recovery.
- **`main_data_storage`:** ONLINE, about 5.4 TiB, and only about 22 GB used.
  - `mirror-0` is 2x 4 TB ADATA HD710 Pro on USB (`sdf`, `sdg`, alert `PoolUSBDisks`). Both halves share the USB path, so a USB reset can fault the whole vdev.
  - `mirror-1` is a WD2003FYPS at about 50,000 power-on hours (`sde`) plus an ST2000LM007, a 2.5-inch 5400 rpm drive that is likely SMR (`sdb`). `sdb` shows SMART 199 CRC errors (a cable problem, not media).
  - Losing both disks of either mirror loses the whole pool.
  - **Operator-confirmed: every disk in the main pool is an external enclosure.** TrueNAS reports bus `USB` for `sdf` and `sdg`, but `ATA` for `sde` and `sdb` (a bridge or eSATA dock can present as ATA). Treat the whole pool as external until it is physically verified. The HD710 Pro is a bus-powered 2.5-inch portable drive, and 4 TB 2.5-inch mechanisms are typically SMR, so `mirror-0` is probably SMR as well as USB. See section 14.3a.
- **`core-components`:** a two-SSD stripe with no redundancy (`sdc`, `sdd`); the docs say "single disk". It hosts the apps (Scrutiny), and possibly the system dataset (to verify).
- **Boot:** probably a single 120 GB Kingston SSD at about 21,500 hours (`sda`); to verify with the boot pool state.
- **Protection gaps:**
  - `usedbysnapshots = 0` on `main_data_storage`: there is no periodic snapshot task.
  - The guest disks sit directly in the pool's root dataset (`/mnt/main_data_storage`), so they cannot get their own snapshot or replication policy.
  - Backups (`truenas-nfs-logs`) live on the same pool as the data, which was flagged in the CT-PG recovery runbook.
- **Scrubs:** weekly on Sunday at 00:00 UTC for both pools, with the default 35-day threshold, so in practice about every 5 weeks. The last run (2026-11-22, 0 errors) finished at 08:00 and 10:12 UTC; the main scrub takes about 2.2 hours and may overlap the Sunday vzdump cron (nodes run on UTC). `autotrim` is off on the SSD pool.
- **SMART:** the latest short tests pass on all seven disks (`sde` at about 50,200 hours, `sda` at about 21,600).
- **NFS exports:** four, all open to the whole `/16` with root mapped to root: the pool root, `ct-templates`, `logs`, and `oci-images` (unused, 98 KB). The `k8s-csi` dataset (147 KB) has no export of its own.
- **NFS clients:** node-1, node-3, node-4, node-2 (from a non-ring0 address on 2026-12-16; from its ring0 address on 2026-12-17), k8s-worker-b (NFS v4.2, NFS CSI) and the QDevice Pi. The QDevice depending on the NAS is a coupling to remove.
- **Apps:** Scrutiny is running. The TrueNAS Tailscale app is stopped (decide whether to remove or keep it). Both have pending updates.
- **MCP gaps:**
  - `truenas_list_disks` fails on 25.04.2, because `disk.temperature_alerts` now requires a `names` argument.
  - `pve_list_tasks` fails whenever `limit` is passed (`/cluster/tasks` does not accept it); it works with no arguments.
  - The MCP token lacks `VM.Config.Options` on `/vms/<pg-ct>`, while other guests' configs read fine.

### 14.2 Target resilience model (3-2-1 plus a smaller blast radius)
```mermaid
flowchart LR
  guests[PVE guests] -->|NFS hard mounts| nas["TrueNAS main pool"]
  nas -->|"hourly ZFS snapshots"| snaps[Local snapshots]
  nas -->|"ZFS replication over SSH"| replica["Second ZFS target on separate hardware"]
  pbs["PBS or vzdump"] -->|"nightly, verified"| replica
  pg["CT-PG Postgres"] -->|"WAL archive and base backups"| s3["S3 in the selected Region, encrypted"]
  nas -->|"TrueNAS Cloud Backup: configs and dumps"| s3
  pg -.->|"streaming replica on local-lvm"| pgr["Replica on another node"]
```
- **Copy 1:** the NAS pool, with hourly, daily and weekly snapshots (fast rollback from human error or ransomware).
- **Copy 2:** separate hardware on the LAN. A ZFS replication target, which can be a small box with one CMR disk because the data is about 22 GB today. Optionally Proxmox Backup Server for deduplicated, verified guest backups.
- **Copy 3:** off-site, in S3 in the project's selected Region (us-east-2). This holds the encrypted TrueNAS Cloud Backup (restic-based) of vzdump archives, the TrueNAS config export and the Postgres WAL/base backups. Expect well under 1 USD a month at current size. No cross-Region replication (AWS project constraint).
- **Smaller blast radius:** the Compose app guests are stateless and can be rebuilt from bundles, so they can live on `local-lvm` and run as 2x active/active on two nodes (this makes caveat C2's two-guest option possible without the NAS). Only the stateful tier needs the NAS: Postgres, Prometheus TSDB, Hatchet config, edge-gw Tailscale state. Postgres also gets a streaming replica on another node's local storage, so a NAS outage becomes a manual promote, not a restore.

### 14.3 Hardening tiers
Decided 2026-12-16: tier 1 is approved, plus a small second box as the LAN replication target (tier 2, item 1). A managed UPS already exists, so tier 1 item 5 is NUT configuration only, with no purchase.
**Tier 0: no spend, do first (P-1 gate)**
1. Replace or reseat the `sdb` SATA cable. Clear and watch SMART 199.
2. Create a dedicated dataset `main_data_storage/pve` (64K recordsize, lz4, `atime=off`, `sync=standard`). Export it as a new PVE storage ID, then move the guest disks into it with PVE "Move disk / Move volume", one guest at a time during a window. Retire the root export afterwards, so the root dataset holds only child datasets.
3. Add periodic snapshot tasks for `pve` and `logs`: hourly kept 48, daily kept 14, weekly kept 8. These are crash-consistent; Postgres consistency comes from item 7 and section 14.2.
4. Schedule the TrueNAS config export (config DB plus secret seed) weekly, encrypted with age, off-box. Store it outside git and never print it.
5. Scrubs: keep weekly, set the threshold to 14 days for the aging disks, and move them clear of the vzdump window. Run a SMART short test daily and a long test monthly. Enable `autotrim` on the SSD pool.
6. Alerting: TrueNAS alert services to email, plus the TrueNAS reporting (Graphite) exporter into CT-MON's Prometheus through `graphite_exporter`. Add alert rules for pool degraded, a disk removed (catches USB resets), SMART failures, snapshot age, replication age, and scrub age over 15 days. Uptime Kuma probes NFS TCP 2049.
7. Fix the backup placement: vzdump of CT-PG and CT-MON to `truenas-nfs-logs` plus a copy off the pool (copy 2 or 3), and a scheduled logical `pg_dump` off the NAS. This closes the gap from the CT-PG incident.
8. Tighten the NFS ACLs to the PVE node IPs (and the stateful guests, if any mount directly). Remove the QDevice Pi's mount (move its Grafana data to local disk), remove the unused `oci-images` export now, and remove the `k8s-csi` dataset at K8s retirement (it is reached through the root export, which goes away with item 2).
9. Pool roles (live 2026-12-21): HA NFS stays off `core-components`. Gated reconfigure after an off-box copy: shrink `main_data_storage` to ATA/internal `mirror-1` only (~1.8 TiB) and create a USB pool on `mirror-0` (~3.6 TiB) as the on-box snapshot/replication target. Off-box copies remain a separate `nas-offbox` item. Do not treat the live striped pool as two pools. Tier 1 still replaces the external disks.

**Tier 1: low spend (decide the budget)**
1. Move the main pool off external enclosures onto internal 3.5-inch CMR NAS drives (board SATA or an LSI HBA in IT mode such as a 9207-8i). Preferred method: a new internal pool plus `zfs send/recv` plus repointing the storage IDs (section 14.3a), not in-place resilvers.
2. Retire the 50,000-hour WD Green-era drive and the likely-SMR 2.5-inch drive as part of the same move. Reuse the HD710 Pro drives as rotating offline backups.
3. Make `core-components` redundant: `zpool attach` a partner to each SSD (two 2-way mirrors), or rebuild it as one mirror after moving the apps and system dataset temporarily to `main_data_storage`. It only holds about 1.8 GB.
4. Mirror the boot pool (attach a second SSD).
5. Configure NUT on the existing managed UPS (connected by USB to the NAS): TrueNAS as the NUT primary and the PVE nodes as secondaries.
   - Shutdown triggers: battery below 50% or more than 5 minutes on battery.
   - Test it in a maintenance window by pulling mains with the deploys paused. Wire it to the existing ordered shutdown (`pve_shutdown_cluster`, then `truenas_shutdown`), so a power loss runs the same path as the documented full-lab shutdown.

**Tier 2: architecture**
1. A second ZFS box as the replication target (approved), running TrueNAS Replication Tasks hourly.
   - Sizing: 2 CMR disks in a mirror sized to `main_data_storage` growth (2 to 4 TB is ample at 22 GB used), 8 GiB or more of RAM (ECC if the platform allows), and TrueNAS SCALE or plain Debian with ZFS.
   - Placement: its own power outlet on the UPS, and a different physical location in the house if possible.
   - It also hosts PBS (item 3), so guest backups never share the primary NAS.
2. Postgres PITR: pgBackRest or WAL-G from CT-PG to S3, plus a streaming replica on another node's `local-lvm`. The promote runbook stays manual, because the database is never auto-failed-over.
3. Optional PBS (on the replication box, not on the NAS) with verify and prune jobs, replacing ad-hoc vzdump crons.
4. Not recommended: Ceph across the 4 small nodes, or a second TrueNAS in active/standby. Both are large operational costs for a lab.

### 14.3a The external (USB) disk caveat for the main pool
Today the entire HA data path is NFS, on ZFS, over external USB enclosures with 2.5-inch 5400 rpm and probably SMR drives. That is the weakest layer in the whole architecture, and it shapes the decisions below.

**Failure modes**
- **USB link resets** (UAS or bridge firmware) make ZFS mark a disk `REMOVED` or `FAULTED`. If both halves of a mirror sit on the same xHCI controller or hub, one reset can drop both at once. The pool then suspends (`failmode=wait`), and every NFS-backed guest on every node hangs at the same moment.
- **Enclosure firmware sleep timers** ignore TrueNAS `hddstandby=ALWAYS ON`. A drive that spins down inside its enclosure can time out on wake and drop out of the pool.
- **Bus power:** bus-powered 2.5-inch drives brown out under a marginal port, a long cable or a hub, especially during spin-up after a power event.
- **SMART visibility:** SAT passthrough through USB bridges is partial, so Scrutiny and SMART tests may miss early warnings. The `sdb` CRC errors are exactly this class of link problem.
- **SMR plus USB resilvers:** rebuilding a 4 TB SMR mirror member over USB can take a day or more. During that time the mirror has a single copy, so a second drop in the same window loses the pool.
- **Physical handling:** a cable bump or a moved enclosure is an outage for the whole lab.

**Performance impact (feeds section 11)**
- Random IOPS: roughly 60 to 100 per 2.5-inch 5400 rpm drive, and SMR drives degrade badly under sustained random writes once their CMR cache zone fills. A two-mirror stripe gives very modest random write IOPS for every guest combined.
- Sync writes: NFS from PVE plus `sync=standard` sends every Postgres fsync to the ZIL on these drives, with no SLOG. Expect fsync latency in the tens of milliseconds under load. Measure it with `pg_test_fsync` inside CT-PG (read-only to the data) before and after tier 1.
- Throughput: USB 3.0 (5 Gbps) shared per controller. It is fine for sequential backups, and it is the bottleneck for image pulls and layer extraction on NFS-backed guests.
- Conclusion: until tier 1 lands, the NAS should be the capacity and protection tier, not the hot I/O tier. This strengthens section 14.2: app guests and Docker layers go on node `local-lvm`, the stateful guests stay on the NAS only for HA, and Postgres gets a NAS-independent replica.

**Interim mitigations (part of tier 0; zero spend, P-1 gate)**
1. Map the USB topology on the NAS (WebUI shell or a read-only `lsusb -t` and `dmesg` review). Put each mirror half on a different controller (for example Intel xHCI on one side and the board's secondary controller on the other), using rear ports wired directly to the board. No hubs and no front-panel ports.
2. Power: use externally powered enclosures where they exist. For bus-powered HD710 Pro drives, use short, high-quality cables, and keep the NAS USB ports on the UPS-backed supply (they already are, through the NAS).
3. Disable or extend the enclosure sleep timers if the vendor tool allows it. Otherwise confirm in `dmesg` that no drops follow idle periods.
4. Keep the pool `failmode=wait`, and document the recovery after a drop: reconnect, then `zpool online` / `zpool clear` (WebUI), then a delta resilver. A drop with no data loss only resilvers the changes since.
5. Alert on any `REMOVED` or `FAULTED` vdev member, on USB reset lines in the TrueNAS logs (through Graphite or syslog to CT-MON), and on scrubs taking much longer than the 2.2-hour baseline.
6. Physically secure the enclosures (strapped, labeled per mirror), and avoid touching the NAS while a resilver or scrub runs.
7. Order of protection: get the off-box copy (second box or S3) in place before any disk swap, so a failed resilver costs a restore, not the data.

**Tier 1 replacement path (approved budget)**
- Replace the external pool with internal 3.5-inch CMR NAS drives on the board's SATA ports or an HBA in IT mode. Replace one mirror member at a time, resilvering in between, starting with `mirror-1` (the oldest disk plus the CRC-error disk), then `mirror-0`.
- Alternative with less resilver risk: build a new internal pool beside the old one, replicate with `zfs send/recv`, repoint the PVE NFS storage IDs during a maintenance window, then retire the external pool. Prefer this one, because the data is only about 22 GB and avoids four SMR/USB resilvers.
- Reuse the HD710 Pro drives as rotating offline backups (a monthly `zfs send` to one drive, stored away from the NAS). USB is fine for cold, offline copies, which gives a fourth copy against ransomware or a site event.
- Add a small mirrored SLOG only if `pg_test_fsync` is still poor on the internal CMR pool, and only with SSDs that have power-loss protection. Consumer SSDs without power-loss protection must not be used as SLOG.

### 14.4 Planned NAS maintenance (updates, disk swaps)
- NFS hard mounts make guests pause I/O while the NAS is gone instead of erroring. Short reboots (3 to 5 minutes) are usually survived, but treat them as an outage anyway.
- Order:
  1. Announce the window.
  2. Pause deploys (disable the environment or hold the concurrency group).
  3. Stop the app guests.
  4. Run a Postgres `CHECKPOINT`, then stop CT-PG.
  5. Run `truenas_reboot(plan_only=true, expected_clients=[...])`, then the real reboot with approval.
  6. Wait for pool ONLINE and NFS clients back.
  7. Start CT-PG, then the app guests, then smoke.
- Apply TrueNAS updates only after the release has been out for 2 or more weeks, and only after a fresh config export.

### 14.5 MCP and automation changes (papita-proxmox-lab)
- Fix `truenas_list_disks`: pass `names` to `disk.temperature_alerts`, and add a regression test against the 25.04.2 API schema.
- New read tools:
  - `truenas_list_snapshot_tasks`, `truenas_list_replication_tasks`, `truenas_list_cloud_backup_tasks`;
  - `truenas_get_boot_state` (boot pool topology);
  - `truenas_resilience_report`, which flags USB vdevs, non-redundant pools, snapshot or replication age, SMART CRC counters, and scrub/vzdump overlap.
- A write tool for snapshot tasks is optional, and gated with `confirm=true` like the existing writes.
- Update `docs/ARCHITECTURE.md` section 6 (the `core-components` topology, USB vdev, child dataset) and the TIPSNTRICKS runbooks.

## 15. Attending the cluster (operations model)
"Attending" means a routine where the lab tells you when it needs you, plus short runbooks for when it does. Only read-only checks are automated; every remedial action stays human-approved (guardrails).

### 15.1 Automated read-only health checks
- **Mechanism:** a `papita-lab-health` exporter on CT-MON. It runs every 5 minutes, calls the existing MCP package implementations (proxmox-ve and truenas, both read-only), and writes Prometheus textfile metrics. Alertmanager routes to email or Slack. A daily digest workflow on CT-RUNNER posts a summary (optional).
- **Signals and thresholds:**
  - Quorum lost, or any node offline for more than 10 minutes (would have caught node-3 within minutes, not days).
  - Any HA service in `error`, or `freeze` for more than 30 minutes (would have caught `ct:PG`).
  - QDevice disconnected.
  - NAS alerts at WARNING or above, pool not ONLINE, a disk removed, a SMART failure or CRC increase.
  - Snapshot age over 2 hours, replication age over 26 hours, off-site backup age over 26 hours, scrub age over 15 days.
  - Any PVE node missing from the NFS client list.
  - Compose drift failing (section 4), certificate expiry within 14 days (Caddy), and AWS SSM sync staleness (edge and guests).

### 15.2 Cadence
- **Daily (2 minutes):** read the digest. A green digest needs no action.
- **Weekly (15 minutes):** Scrutiny trends, scrub and SMART results, backup job results, pending updates. Check node-3 and other nodes' upgrade logs.
- **Monthly (1 hour):**
  - A restore drill: `pct restore` to a scratch VMID without starting it (same-IP rule), and a Postgres PITR to a scratch instance.
  - A planned node-maintenance drill.
  - Verify the TrueNAS config export.
- **Quarterly:** disk age and capacity review, a TrueNAS minor update window, a Tailscale ACL review, the AWS Free plan status (expiry 2027-04), and practising the ordered full-lab shutdown and wake-lab.

### 15.3 Planned node maintenance (fixes the freeze trap)
- With `shutdown_policy=freeze`, a plain node reboot freezes its HA guests in place, and they stay down until the node returns. That is how `vm:W1` stayed down from 2026-12-15 until the operator restarted it.
- Use PVE node maintenance mode (`ha-manager crm-command node-maintenance enable <node>`) before planned reboots. HA guests migrate off, the node is patched and rebooted, then maintenance is disabled and guests move back by affinity.
- One node at a time, and never while another node or the QDevice is degraded.
- Disable unattended automatic reboots from the node upgrade cron (setup step 1). Keep the unattended security downloads, but run reboots inside the attended rolling window. The node-3 outage lines up with the 23:00 local sleep schedule, not the Saturday upgrade cron (section 16.1).

### 15.4 Incident runbooks (add to TIPSNTRICKS; each starts with read-only diagnosis)
- **Node offline:** check power and WoL (`pve_wake_on_lan`, approval needed), then console, then `journalctl -b -1` after it boots. If it is out for long, consider maintenance mode on the survivors to avoid a second failure causing fencing.
- **HA service in `error`:**
  1. `ha-manager status`, `pct status`, `journalctl -u pve-ha-lrm`.
  2. Fix the cause.
  3. `ha-manager set <sid> --state disabled`, then `--state started`, with approval.
  4. For CT-PG, follow `MISC-CORE-RECOVERY.md` if the data is suspect.
- **NAS degraded (disk or USB drop):** stop the scrub, check `zpool status` through MCP, re-seat or replace, and resilver with deploys paused. Do not reboot the NAS during a resilver.
- **NAS down:** guests hang on hard mounts. Do not hard-reset the PVE nodes. Restore the NAS, wait for NFS, then check guests. If it is down for more than 1 hour, promote the Postgres replica (manual, section 14.2) and keep the apps read-only or degraded.
- **Quorum lost:** do not use `pvecm expected 1` unless you are certain the other side is dead (split-brain risk). Restore the QDevice or a node first.
- **Edge path down:** follow scenarios S7 and C6. Check the relay, then Tailscale, then Caddy.

## 16. Daily partial shutdown (23:00 to 07:00 local)
Decision: **partial** nightly shutdown. An always-on core keeps Piggies prod serving; the other nodes and day-only guests power off.

### 16.1 What exists today (review of papita-proxmox-lab)
- **No committed schedule.** The repo has only manual and agent-driven pieces:
  - `pve_shutdown_cluster`, a staged MCP tool for **full** shutdown only, with confirmation and `reason` on each call, never on auto-run;
  - `truenas_shutdown`;
  - `./deploy/proxmox.sh stop-cluster` and `wake-lab` (WoL from the QDevice Pi);
  - the main-node WoL in `post-startup-proc.sh`.
  The committed `default.wol.macs` is a template with every entry commented out. The real schedule is an uncommitted cron or timer on the Pi or a node.
- **Evidence it already runs at 23:00.** node-3's last HA heartbeat was 04:00:22 UTC, which is 23:00 local (UTC-5). It never woke up, and `vm:W1` stayed frozen by `shutdown_policy=freeze`, which is working as designed. The "node-3 incident" is most likely a failed wake. Nothing alerted, so it went unnoticed for over a day.
- **Stale assumptions in the runbook** (`MCP_POWER_PLAN.md`, `TIPSNTRICKS.md`, `default.wol.macs` comments):
  - TrueNAS reachable only through a router VM. OpenWrt now runs on a separate Pi, so the NAS no longer needs a delayed shutdown.
  - 5 votes with "node-1 holds 2 of 5"; the cluster now has 4 nodes (node-2 rejoined 2026-12-16) plus a QDevice.
  - `pve_shutdown_cluster` refuses when the entry node hosts HA guests, and node-1 hosts CT-PG, CT-MON, CT-SYNC and vm:CP.
- **Conflicting job:** the daily `papita-k8s-ha-maintenance` run at 03:15 has `ENABLE_HA_RECOVERY=1` and runs inside the sleep window. It can try to recover HA resources that are frozen on sleeping peers.
- **Why K8s does not fit a daily partial shutdown:**
  - There is a single control-plane VM with stacked etcd (vm:CP, on node-1's `local-lvm`), so the API survives the night only while node-1 is awake, and it has no redundancy at any time. The workers (vm:W1 on node-3, vm:W2 on node-4) are on node-local disks, so a sleeping worker's pods only come back if they fit on the awake worker.
  - Frozen workers keep nodes cordoned, which is why the maintenance cron has to uncordon them.
  - A cold start takes many layers (etcd, kube-vip, MetalLB, CNI, pods).
  - So prod cannot really be "core" today.

### 16.2 Target: always-on core plus day-only peers
- **Four nodes change the shape (2026-12-16).** With node-2 kept, one node plus the QDevice can no longer hold quorum (gate G0 below), so the always-on set is a **core pair**: the core node plus a quorum partner (proposed: node-4, which runs the HA manager and k8s-worker-b, so K8s keeps one worker overnight until P5). The partner carries no extra core guests; it exists for votes and as an overnight HA target for NFS-backed CTs. Day-only peers: node-2 and node-3.
- **Always on:** QDevice Pi, OpenWrt Pi, TrueNAS, the quorum partner, and one **core node** (proposed: node-1, which already hosts CT-PG, CT-MON and CT-RUNNER) running:
  - CT-PG (Postgres);
  - CT-HATCHET (Hatchet);
  - edge-a (CT-EDGE-A, the preferred Keepalived VIP holder);
  - PIGGIES_PROD (or prod guest 1 under C2);
  - CT-MON (monitoring, so prod is still alerted overnight);
  - CT-RUNNER (the runner, so prod stays deployable 24/7).
  - Estimated allocation: about 20 GiB of the node's ~31 GiB.
- **Day only (peers):** edge-b, prod guest 2 (under C2), CT-SMM save-ma-money (its Gmail ingest catches up at 07:00 through the 24-hour lookback), and the K8s VMs until P5.
- **On demand:** none in this program. `CT-PREPROD` is not provisioned.
- **The NAS is not power-cycled daily.** That protects the USB disks from daily spin cycles and USB re-enumeration (section 14.3a), and keeps CT-PG's hard NFS mounts valid.
- **Trade-off:** overnight, the core pair plus the QDevice hold exactly the quorum, so losing **either** pair node drops quorum and the survivor self-fences through its watchdog. That is two overnight single points of failure instead of one. Mitigation: when a pair node goes offline at night, the power controller sends WoL to both peers at once; quorum returns after a 2 to 4 minute boot and HA recovers the NFS-backed guests.
- **Gate G0 (must pass before any nightly peer shutdown):** the core pair plus the QDevice must be quorate on their own.
  - With 4 nodes, `pvecm qdevice setup` gives the QDevice 1 vote (the N-1 vote rule applies only to odd node counts): 5 votes in total, quorum 3. The core pair plus the QDevice holds 3 of 5, which is quorate; a single node plus the QDevice holds 2 and is **not**, so the core node's HA watchdog would fence it within about 60 seconds.
  - node-2 joined while the QDevice was configured, so the live QDevice votes may still reflect the 3-node layout. If `pvecm status` does not show 4 node votes plus 1 QDevice vote, remove and set up the QDevice again in an approved window (step 5b).
  - Verify read-only with `pvecm status` (expected votes, total votes, quorum, QDevice votes).
  - Rejected alternative: giving the QDevice N-1 = 3 votes on 4 nodes, so that one node plus the QDevice is quorate. Proxmox does not support that layout for even node counts, and losing the QDevice would then make every node a single point of failure.
  - Never use `FORCE_QUORUM_IF_ISOLATED` or `pvecm expected 1` as a workaround.
  - The nightly sleep has been suspended by the operator since 2026-12-16 and stays off until G0 passes.

### 16.3 Power controller on the QDevice Pi
- **What it is:** a versioned `deploy/setup/misc/cluster/papita-lab-power.sh` that replaces the live cron.
  - It runs in API mode, like the maintenance script.
  - It uses a dedicated PVE token with `Sys.Audit`, `VM.PowerMgmt` and `Sys.PowerMgmt` only.
  - Installed by a new `proxmox.sh setup-lab-power` action.
  - Systemd timers: `papita-lab-sleep.timer` (23:00) and `papita-lab-wake.timer` (06:30), both with `Persistent=false`, so a missed sleep never runs at boot.
  - Controls: `/etc/papita/lab-power.hold` skips one night, and `PAPITA_LAB_POWER_MODE=partial|off` sets the mode.
  - WoL MACs live in a Pi-local file and are never committed.
- **Sleep sequence (23:00).** Any failed check aborts the run and sends a notification.
  1. Preflight:
     - the cluster is quorate, and the projected votes after peer shutdown are at least the quorum (G0);
     - every `core` guest is running on the core node. If one is not, skip the night and alert; no nightly migrations;
     - no HA service in `error`, and no running vzdump, migration or replication task;
     - the NAS pool is healthy, with no resilver running.
  2. Create an Alertmanager silence for peer-offline and day-only guest alerts, expiring at 07:15.
  3. On each peer, run `stopall` with a timeout of 180 s or more (longer than every `stop_grace_period`), then shut the node down and wait until it is offline.
  4. Verify: the core node is still quorate, `papita-lab-health` reports the core guests healthy, edge-a holds the VIP, and a CloudFront smoke test passes.
- **Wake sequence (06:30):**
  1. Send WoL to each peer, wait for `:8006`, and retry up to 3 times within 10 minutes.
  2. Wait for full quorum; frozen HA guests resume on their own. Day-only guests start through `onboot=1`.
  3. Run `papita-lab-health` and the drift check, end the silence, and post an "awake" digest. Alert immediately if a peer is missing: the node-3 case would have alerted at about 06:45.
- **Full shutdown** (long absence, or a UPS power event) keeps the MCP runbook, updated:
  - The NAS goes **last** with no delay, since the router is a Pi.
  - Use the 4-node vote math (5 votes, quorum 3).
  - Revisit the entry-node HA refusal for the new placement.
  - NUT (tier 1) triggers the same ordered path.

### 16.4 Guest and app adaptations
- **PVE guest config (hub):**
  - Core guests get `onboot=1` with a startup order on the core node: CT-PG (order 1, `up=30`), then CT-HATCHET (order 2, `up=20`), then CT-MON and CT-RUNNER, then edge-a, then PIGGIES_PROD.
  - HA node-affinity prefers the core node, so guests return there after a daytime failover.
- **Compose:**
  - `restart: unless-stopped` on long-running services, so containers come back after a node boot without a reconcile.
  - `stop_grace_period` per Hatchet worker, matched to its task timeouts (section 17.5), and 60 s for the preprod Postgres. Set each guest's PVE shutdown timeout to its longest grace period plus 30 s.
  - `depends_on` cannot cross guests, so the API and workers must keep retrying CT-PG and CT-HATCHET at boot. The restart policy plus the healthchecks handle that.
- **Deploys:** `compose-sync` fails fast, with a clear message, for `daytime` or `on-demand` environments whose guest is asleep. Prod is `core`, so it is unaffected.
- **Edge:**
  - Caddy health checks drop the sleeping upstreams (edge-b, prod guest 2), and the relay's dual upstream (C6) covers the tailnet side.
  - Caddy's certificate storage must be on persistent disk, not tmpfs. Otherwise the daily restart of edge-b re-issues certificates and hits Let's Encrypt's duplicate-certificate limit.
- **Secrets:** `/run/papita-secrets` is tmpfs, so day-only guests need SSM at 06:30. If AWS is unreachable they stay down and the wake run alerts.

### 16.5 Job calendar (move anything that needs a sleeping host)
- **Node upgrade cron** (Saturday 04:00): it never runs on sleeping peers. Move it to the attended rolling window (section 15.3).
- **K8s maintenance** (03:15): turn off HA recovery now (step 5b) and retire it in P5.
- **vzdump** (Sunday 02:00, per node): the peers' guests are never backed up. Use a cluster backup job at 21:00 for day-only guests and keep 02:00 for core guests.
- **SMART scans on the nodes** (monthly 03:00): move to 20:00.
- **Jobs that need no change:**
  - Tailscale cert renewal (every 12 hours): the core node keeps renewing, and the peers renew when they wake.
  - The NAS scrub, snapshots, Cloud Backup and replication: the NAS is always on.
  - Postgres WAL archiving and base backups: CT-PG is core.
  - Piggies' prod Hatchet crons (hourly scans, the daily reorder evaluation): CT-HATCHET and prod are core. Hatchet crons are UTC, so `0 6 * * *` runs at 01:00 local, inside the window; confirm that is intended (section 17.4).
- **Jobs that do need a change:** crons of tenants whose workers sleep (PIGGIES_PREPROD, save-ma-money) keep firing on the always-on engine and fail with scheduling timeouts. See section 17.4.
- **Drift workflow:** schedule it at 07:30 and 20:00, when everything is awake.

### 16.6 Scenarios (extend section 10)
- **S15, a normal night:** sleep at 23:00; prod serves from the core node; wake at 06:30; everything is green by 07:00.
- **S16, a peer fails to wake** (2026-12-16's node-3): alert by about 06:45. The day runs on the core pair plus one peer, with HA capacity reduced. A human checks WoL, BIOS and power.
- **S16b, a core-pair node fails overnight:** quorum drops and the survivor self-fences. The controller wakes both peers; after about 2 to 4 minutes quorum returns and HA recovers the NFS-backed guests on the awake nodes (local-disk VMs only restart in place).
- **S17, a core guest is on a peer at 23:00** (after a daytime failover): sleep is skipped and an alert is sent. A human relocates the guest the next day.
- **S18, a power cut overnight:** the UPS runs NUT, which shuts down the core node first and the NAS last. BIOS "restore on AC power" plus the 06:30 wake bring the lab back.
- **S19, a deploy running at 23:00:** prod (core) is unaffected; deploys to day-only environments are refused from 22:45.
- **S20, a cluster membership change:** the projected-votes preflight aborts sleep until G0 is re-verified.

### 16.7 Performance and energy (estimates)
- **Energy:** with 2 of 4 nodes off 8 hours a day, node energy drops by about 17% (NAS and Pis excluded; the earlier 3-node estimate was 22%).
- **Wake time:** a node boot plus the Compose guests is ready in about 2 to 4 minutes, compared with about 10 to 20 minutes for K8s (etcd, kubelet, pods), plus the cordon cleanup.
- **Overnight capacity:** prod p95 should be unaffected at night-time traffic, but there is no HA headroom (section 16.2).

## 17. Hatchet outside Kubernetes

### 17.1 What changes when Hatchet leaves K8s (Hatchet docs, checked 2026-12-16)
- **Addressing.** A worker dials the `grpc_broadcast_address` embedded in its token unless `HATCHET_CLIENT_HOST_PORT` overrides it; the token also carries `server_url` for REST calls. Changing the broadcast address or server URL requires re-issuing tokens. Today both apps point at `hatchet-lite-grpc.orchestrator.svc.cluster.local:7070`, which does not resolve outside the cluster.
- **Transport.** The engine defaults to TLS (`SERVER_GRPC_INSECURE=false`, TLS 1.3 minimum). Both apps run `HATCHET_CLIENT_TLS_STRATEGY=none` today, which is acceptable inside the cluster network but would send tokens and task payloads over the LAN in clear on Compose.
- **Crons.**
  - They are evaluated in UTC.
  - A tick that comes due while the engine is down is skipped, never replayed.
  - If the engine is up but no worker is connected, the run is still created and queued, then fails with `SCHEDULING_TIMED_OUT` once `schedule_timeout` passes (5 minutes by default). It shows as `FAILED` and is never retried.
  - One-time scheduled runs are different: they fire once after the engine recovers.
- **Worker liveness.** Workers heartbeat every 4 s; after 30 s without one, the engine re-queues their in-flight tasks. If the engine loses its database (CT-PG restart), it pauses reassignment until it has recorded heartbeats again for 1 minute, so a database blip does not cause mass reassignment.
- **Shutdown.**
  - On SIGTERM the worker pauses itself at the engine and drains running tasks until the grace period ends.
  - A SIGKILL leaves tasks to be reassigned after the heartbeat timeout.
  - Python SDK 1.32.1 fixed draining when only the parent process gets the signal. Both apps' pins are above that: Piggies `>=1.46,<3`, save-ma-money `>=2.0.3,<3`.
  - SDK v2 needs engine v0.80.0 or newer.
- **Startup guard.** `DATABASE_ENFORCE_UTC_TIMEZONE=true` (the default) stops the engine at startup if the database timezone is not UTC.
- **Limits.** Tenant limits (default 2,000 task runs per 24 hours) apply only with `SERVER_ENFORCE_LIMITS=true` (default false). Piggies prod's two 60-second crons alone create 2,880 runs a day, so enabling limits without raising them would break prod with `RESOURCE_EXHAUSTED`.
- **Sizing.** Hatchet documents Lite as meant for development and low-volume use. That is what K8s runs today, so moving it is not a regression; the scale levers are in 17.7.

### 17.2 Preflight (read-only, before P1c)
1. Engine version in the hub values: it must be v0.80.0 or newer if any worker resolves SDK v2 (save-ma-money already requires v2; Piggies can resolve it on its next lock update).
2. `SHOW timezone` for the `hatchet` connection on CT-PG must report UTC.
3. Current `SERVER_MSGQUEUE_KIND` (Lite uses Postgres): keep the same kind on CT-HATCHET, and drain the queue at cutover anyway.
4. Keysets: confirm the master and JWT keysets live in the K8s Secret, not only in a generated `/config` volume. If they exist only in the volume, export them to SSM first. A CT-HATCHET rebuild without them invalidates every token.
5. Confirm `SERVER_ENFORCE_LIMITS` is unset, and set it to `false` explicitly in CT-HATCHET's env so a copied template cannot switch it on.
6. List the tenants and the crons registered per tenant (dashboard, read only).

### 17.3 Transport and identity
- **Names:** `hatchet-grpc.<LAB_DOMAIN>` for gRPC and `hatchet.<LAB_DOMAIN>` for the dashboard and REST. Both are LAN DNS records on OpenWrt, resolvable from the K8s pods (during the strangler phase) and from the guests. Use names in tokens, never IPs, so a re-IP does not force another token re-issue.
- **Recommended: Caddy on CT-HATCHET.**
  - Caddy uses the same build as edge-gw (route53 module, DNS-01 certificate).
  - gRPC goes through `reverse_proxy h2c://127.0.0.1:7070` with `flush_interval -1`, and the dashboard through `127.0.0.1:8888`.
  - Hatchet keeps `SERVER_GRPC_INSECURE=t` but binds only to loopback inside the guest.
  - Engine env:
    - `SERVER_GRPC_BROADCAST_ADDRESS=hatchet-grpc.<LAB_DOMAIN>:443`
    - `SERVER_URL=https://hatchet.<LAB_DOMAIN>`
    - `SERVER_AUTH_COOKIE_DOMAIN=hatchet.<LAB_DOMAIN>`
    - `SERVER_AUTH_COOKIE_INSECURE=f`
    - `SERVER_INTERNAL_CLIENT_INTERNAL_GRPC_BROADCAST_ADDRESS=127.0.0.1:7070`
    - `SERVER_ALLOW_SIGNUP=f`
    - keysets loaded through `*_KEYSET_FILE`.
  - Why Caddy: certificates renew in place without restarting the engine, the lab uses one certificate tool, and the dashboard gets HTTPS too.
  - Alternative: native engine TLS (`SERVER_GRPC_INSECURE=f` with `SERVER_TLS_CERT_FILE` and `SERVER_TLS_KEY_FILE`). It has fewer moving parts, but each renewal needs a certificate sync and an engine restart; hot reload is not verified.
- **Workers:** `HATCHET_CLIENT_HOST_PORT=hatchet-grpc.<LAB_DOMAIN>:443`, `HATCHET_CLIENT_TLS_STRATEGY=tls`, and the token from `/run/papita-secrets`. No custom root CA is needed with a public chain.
- **mTLS:** not needed now. The token authenticates the worker and TLS protects the token. Revisit if CT-HATCHET ever becomes reachable beyond the app security group.
- **Firewall (pve-firewall `stateful` group):**
  - CT-HATCHET:443 accepts only the app guests, the K8s workers during the strangler phase, and the admin tailnet for the dashboard.
  - `:9090` (Prometheus) and `:8733` (health) accept only CT-MON.
- **Framework adapter:** the re-issued tokens carry an `https` server URL and the TLS host, so they pass `papita.jobs.hatchet` validation. The old in-cluster tokens would fail it.

### 17.4 Which engine each tenant uses (decision C17)
- **Scope (2026-12-21):** Piggies preprod is out of scope. Do not build a guest-local preprod Hatchet and do not place `PIGGIES_PREPROD` on CT-HATCHET. The notes below stay as the earlier analysis only. save-ma-money still stays on CT-HATCHET with its cron limited to awake hours.
- **The problem, in numbers:**
  - PIGGIES_PREPROD is on demand (`onboot=0`), so it can be off for days. On the shared engine, its crons (two every 60 s, one every 5 minutes, two hourly, one daily) create about 3,200 runs a day. These end `FAILED` (scheduling timeout) or `CANCELLED` (`CANCEL_NEWEST`).
  - At the default 30-day retention (`SERVER_LIMITS_DEFAULT_TENANT_RETENTION_PERIOD=720h`), that is about 95,000 dead runs in the shared `hatchet` database on CT-PG, the database the Piggies settings already describe as strained under dual-environment load.
  - save-ma-money is day-only: its hourly `email-ingest-cron` would create 8 timed-out runs each night. Harmless, but noisy for alerts.
- **Option A (recommended for PIGGIES_PREPROD): a guest-local Hatchet Lite** with its own Postgres container inside CT-PREPROD, as save-ma-money's local Compose already does.
  - When the guest stops, its engine stops, so ticks are skipped instead of failed.
  - Preprod load leaves CT-PG.
  - Cost: about 0.5 to 1 GiB of RAM in CT-PREPROD, and preprod no longer exercises the shared TLS path. Rehearse that path once on the shared engine during P3 instead.
  - Preprod plaintext stays on the guest's Docker network (`hatchet-lite:7077`).
- **Option B:** keep PIGGIES_PREPROD on CT-HATCHET, slow its crons in the preprod overlay (for example, every 5 minutes), shorten its retention, and exclude it from timeout alerts. This keeps parity but also keeps the noise.
- **Option C (rejected):** pause and resume crons through the Hatchet API from the power controller. Crons defined in task code are re-registered when a worker starts, the pause semantics are unverified, and it would give the power controller Hatchet credentials.
- **save-ma-money (recommended): stay on CT-HATCHET and limit the cron to awake hours** in the prod overlay: `PAPITA_INGESTOR_ORCHESTRATOR_CRON="5 0-3,12-23 * * *"` (UTC, which is 07:05 to 22:05 at UTC-5). The 24-hour lookback covers the night. Re-derive the hours if the local offset changes.
- **Daily crons and missed ticks:**
  - A tick missed because CT-HATCHET was restarting at that minute is lost for the day.
  - Minutely and hourly jobs catch up on the next tick; Piggies' `reorder-policy-eval` (`0 6 * * *`) does not.
  - Add an "already evaluated today" guard plus a second tick (for example, `0 6,14 * * *`) through a Piggies issue.
  - Also confirm that 01:00 local is intended; 06:00 local would be `0 11 * * *`.

### 17.5 Worker lifecycle on Compose
- **PID 1 must be the Python worker.** Use exec form, or `os.execv` as save-ma-money does. Otherwise SIGTERM from `docker stop` never reaches the worker, and every stop becomes a SIGKILL plus a reassignment. Write Piggies' new `deploy/compose` worker services in exec form.
- **Grace periods matched to task timeouts:**
  - Piggies realtime worker (outbox/projector 90 s, scans 30 to 45 minutes): `stop_grace_period: 120s`. Scans still running at that point are reassigned and rerun, so confirm they are idempotent.
  - Piggies heavy worker (receipt-extract and insights, 10 to 15 minutes): either 16 minutes, which makes deploys and maintenance wait that long, or 60 s plus reassignment. The second choice needs both tasks to be idempotent; check before P4.
  - save-ma-money `ingestor-orchestrator` (15-minute timeout): 60 s is enough once the last cron tick is 22:05 local, ahead of the 23:00 stop.
- **Healthchecks:** use the worker health server (`HATCHET_CLIENT_WORKER_HEALTHCHECK_ENABLED`, `:8001/health`) as the Compose healthcheck for every worker. save-ma-money currently has `healthcheck: disable: true`.
- **Boot order across guests:** after a node boot, workers may start before CT-HATCHET is up. The SDK reconnects, and `restart: unless-stopped` covers a failed start, because SDK v2 raises on registration failure. Do not catch that exception in app code; let the process exit non-zero so Docker restarts it.

### 17.6 Framework changes (P0)
- **`compose-pve` template, Hatchet block:**
  - TLS by default (`HATCHET_CLIENT_TLS_STRATEGY=tls`, host from the contract), the token through `secrets[]`, and the worker healthcheck on.
  - Workers use an exec-form command and set `stop_grace_period` per worker.
  - `papita compose check` fails when `TLS_STRATEGY=none` points at anything other than loopback. Guest-local plaintext engines stay out of scope.
- **`papita.jobs.hatchet`** (branch `feat/save-ma-money-extensions`):
  - Plaintext is allowed only for loopback, or for `*.svc[.cluster.local]` with `allow_cluster_plaintext`. A guest-local engine (option A) is reached by its Compose service name (`hatchet-lite:7077`), which the adapter refuses.
  - Choice 1: an explicit `plaintext_hosts` allowlist of single-label service names that refuses dotted names and IPs. Single-label names can fall through to the host's DNS search domain if the service is missing, so the docs must say so.
  - Choice 2: keep the rule and require TLS even guest-locally.
  - Decided 2026-12-24: Choice 2 for Compose. The adapter rule stays as shipped; Compose check refuses plaintext except loopback. Preprod guest-local Hatchet remains out of scope.
- **Scope:** neither app uses the adapter today (both construct `Hatchet()` from `HATCHET_CLIENT_*`), so this does not block P2 to P4.

### 17.7 Monitoring and capacity
- `SERVER_PROMETHEUS_ENABLED=t` (`:9090`) and the engine health endpoint (`:8733`), both scraped from CT-MON.
- Alerts:
  - scheduling timeouts per core tenant;
  - workers per tenant below the expected count;
  - reassignment spikes;
  - engine readiness.
- Retention: 30 days by default; shorter for preprod if it stays on CT-HATCHET (option B).
- Scale levers, in order, all still on Compose:
  1. Move preprod off CT-HATCHET (option A).
  2. `SERVER_MSGQUEUE_KIND=rabbitmq`, with a RabbitMQ container on CT-HATCHET.
  3. Split into the `hatchet-engine`, `hatchet-api` and dashboard images on the same guest.

### 17.8 Scenarios (extend section 10)
- **S21, CT-HATCHET restarts at 06:00 UTC:** the reorder tick is skipped and the guard's 14:00 UTC tick runs it. Minutely jobs resume on the next tick, and workers reconnect on their own.
- **S22, a CT-PG restart:** the engine pauses reassignment and the workers keep their tasks. Reassignment resumes after 1 minute of recorded heartbeats.
- **S23, PIGGIES_PREPROD asleep for 3 days:** under option A, no runs are created. Under option B, about 9,600 dead runs.
- **S24, certificate renewal:** Caddy renews in place, and worker streams survive (verified in P1c).
- **S25, a leaked tenant token:** re-issue that tenant's token, revoke the old one in the dashboard, update SSM, and let the reconcile restart the workers.

## Verification
- `poetry run pytest` (CLI) in the framework, plus bats and shellcheck for the reconcile script, actionlint through `reusable-actions-lint`, template-drift for both targets, and `papita doctor project` on the example.
- In Piggies: `papita compose check` and `papita compose render --env prod` locally, then the gated prod cutover. Preprod deploy is out of scope.
- In save-ma-money: `papita compose check` and `papita compose render --env prod` locally, then the gated P2 deploy.
