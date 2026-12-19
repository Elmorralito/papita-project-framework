# Changelog

All notable changes to every package in this repository. Entries are generated from
Conventional Commits at release time; do not edit released sections by hand.

<!-- version list -->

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
