# Changelog

All notable changes to every package in this repository. Entries are generated from
Conventional Commits at release time; do not edit released sections by hand.

<!-- version list -->

## v0.8.1 (2026-12-29)

### Bug fixes

- **compose-reconcile:** harden bundle extraction, path validation, and container policy (`a52626f`)

## v0.8.0 (2026-12-29)

### Features

- **compose-reconcile:** pass optional /etc/papita/compose.env via --env-file (`c4902e3`)

## v0.7.0 (2026-12-29)

### Features

- **compose:** reject placeholder hosts in merged prod environment (`158fa3f`)

## v0.6.3 (2026-12-29)

### Bug fixes

- **reconcile:** strip sha256: prefix when verifying manifest checksums (`a4b8111`)

## v0.6.2 (2026-12-29)

### Bug fixes

- **ci:** pass expected revision to reconcile deploy command (`6144f63`)

## v0.6.1 (2026-12-29)

### Bug fixes

- **ci:** enforce python3 >= 3.12 and clear stale venv on self-hosted runners (`ed8e2cf`)
- **ci:** use system python3 venv in reusable Compose workflows for Debian 13 runners (`7446fa7`)

## v0.6.0 (2026-12-28)

### Breaking changes

- **cli:** remove the papita agents command and agent pack (`1dfe648`)

## v0.5.1 (2026-12-27)

### Bug fixes

- **deps:** bump TypeScript 7.1.2 while pinning openapi-typegen to TS 5 (`1329b2f`)

## v0.5.0 (2026-12-27)

### Features

- **compose:** add scheduled guest heal workflow (`96d843d`)

## v0.4.1 (2026-12-26)

### Bug fixes

- **compose:** keep one project per app and recover failed deploys (`24c5cd5`)

## v0.4.0 (2026-12-24)

### Features

- **compose:** require Hatchet TLS except on loopback (`8eb24d2`)

## v0.3.1 (2026-12-21)

### Bug fixes

- **release:** regenerate the example after the version stamp (`7b3c2d9`)

## v0.3.0 (2026-12-21)

### Features

- **compose-pve:** finish P0 contract, reconcile, and reusable workflows (`5e6bb25`)
- **cli:** check and render a Compose-on-Proxmox bundle (`33424dd`)

### Bug fixes

- **cli:** load compose only when the compose command runs (`ee8e874`)

## v0.2.0 (2026-12-20)

### Breaking changes

- **jobs:** target hatchet-sdk v2 (`fb0042f`)

### Features

- **auth:** add app access manifest and grant sync contracts (`c411385`)
- **web:** add network zone header guard and require_zones (`60ba470`)
- **auth:** add deterministic key ids and public JWKS export (`9f21dd5`)
- **browser-cli-bridge:** add opt-in CLIs, per-origin consent and MV3 extension (`0f3be4e`)
- **web-core:** refresh session on 401 and add streaming requests (`6137fed`)
- **data:** add shared-null select and partition RLS options (`7748c59`)
- **cli:** scan git worktrees and staged subdirectories in doctor secrets (`caa3c19`)
- **ai:** add Anthropic and Gemini adapters with streaming (`d9f67ad`)

### Bug fixes

- **cli:** skip vendored manifests in versions discovery (`0eb423e`)
- **browser-cli-bridge:** sync extension consent to the native host (`0ea47e1`)

## v0.1.1 (2026-12-19)

### Bug fixes

- **testing:** list papita.auth as an infrastructure adapter dependency (`b94f18a`)
- **web:** render trusted-host rejections in the error envelope (`40a2f88`)

## v0.1.0 (2026-12-14)

### Features

- **template:** split starter code from plumbing, add strictness and a render matrix (`19dce6e`)
- **cli:** add read-only papita subagents and an MCP config template (`3f96cb4`)
- **ts:** add the bridge host, the data layer and the typegen drift gate (`defcc11`)
- **examples:** add minimal-app rendered from the template (`d336ab7`)
- **template:** add the Next.js BFF and Vite SPA frontend profiles (`effb60f`)
- **template:** add the Copier app template (backend, chart, deploy, Compose) (`0e2faa2`)
- **ui:** add data table components and exact decimal helpers (`d571a44`)
- **core:** add exact money helpers and merge-patch models (`bd73fb9`)
- **ci:** add reusable CI and delivery workflows (`285eb0a`)
- **agents:** add agent pack, pre/post tool hooks and pinned Impeccable vendor pack (`ef8258b`)
- **mcp:** add polling jobs, outbox relay, Hatchet adapter and guarded MCP toolkit (`0cc1ad3`)
- **ai:** add plugin registry, ingestion runner and SSRF-guarded AI adapters (`ac4868b`)
- **redis:** add cache, rate limiter, idempotency store and fail-closed sessions (`1268340`)
- **auth:** add papita.auth and papita.crypto (`873788b`)
- **helm:** add hardened-by-default papita-app-lib library chart and example app chart (`905c45e`)
- **next-bff:** add hardened BFF proxy, session cookies, CSRF and nonce CSP (`0038f0b`)
- **ui:** add accessible token-driven React primitives (`e2417de`)
- **web-core:** add API client, typed errors, idempotency, i18n and safe CSV helpers (`da0989c`)
- **cli:** add papita versions and papita release (`e1fffcd`)
- **python:** add papita-platform core, web, data, testing and cli (`7fdef7f`)

### Bug fixes

- **template:** ship .env.example in generated apps (`a1ebc54`)
- **release:** stamp copier framework_version on release (`82fff39`)
- **ts:** keep bridge test fixtures clear of the secret scanner (`458b5de`)
- **template:** set explicit USER 101:101 in the Vite SPA Dockerfile (`43362e8`)
- **ts:** let CommonJS loaders resolve the framework packages (`d4799da`)
- accept SHA-256 commit ids and let probes pass the host check (`2b5cb5d`)
- **ci:** stop zizmor reading an empty ZIZMOR_CONFIG (`f95bc31`)
- **ci:** replace A && B || C input checks in delivery workflows (`bf954d9`)
- harden framework modules from refine review (`74ffac1`)
