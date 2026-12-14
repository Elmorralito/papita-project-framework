# Examples

## minimal-app

[`minimal-app/`](minimal-app/) is a rendered copy of the Copier template in [`template/`](../template/)
for these answers: project name `Minimal App`, owner `example-org`, `strict` profile, no PostgreSQL, no Redis, no frontend.
The other answer sets are not committed; `scripts/check-template-matrix.sh` renders and checks them in CI.
It is the output of `copier copy`, minus the files the generated README tells you to create: there is
no lockfile, the vendored chart is absent, and `backend/requirements/*.txt` hold only their header
comment until `scripts/export-requirements.sh` writes the hashed pins after `poetry lock`.

It is generated, so do not edit it by hand:

- Change the template, then run `scripts/check-template-drift.sh --update` and commit the template
  change together with the regenerated example.
- `scripts/check-template-drift.sh` (no argument) fails when the example differs from what the template
  renders. CI runs the same check in the `Template` job, and a `helm` job lints the example chart
  with the same overlays the framework checks for its own chart.

The answers live in `scripts/check-template-drift.sh`. `framework_root` points the example at this
checkout instead of a release, so the example builds against the framework in this repository. A
generated app repository does not have that answer; it depends on the tagged release.

The example's answers file records the published source (`gh:Elmorralito/papita-project-framework`) and
no commit, so it does not change on every push.

Because `framework_root` is relative, the example only resolves the framework from inside this checkout.
Moving it elsewhere breaks its path dependencies until the answer is changed to match.
