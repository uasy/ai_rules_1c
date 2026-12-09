# Persistent tests

Persistent tests belong to the maintained project suite, not to an active or archived change.
Use an existing project test directory and runner when present; do not copy that suite here.
Otherwise use `openspec/tests/<capability>/`, aligned with the capability names in
[specs](../specs/README.md). This is a distribution convention, not a required OpenSpec CLI layout.

## Ownership and layout

Each capability directory contains its maintained scenarios, executable tests and reusable
fixtures/helpers as needed. Its README identifies the canonical test paths, scenario IDs,
requirement coverage, prerequisites, invocation and known observation limits. Follow the project's
chosen framework and naming; this convention installs no runner and mandates no new framework.
Reference shared helpers instead of copying them across capabilities or changes.

The change's `test-plan.md` maps delta requirements and scenario IDs to canonical tests, expected
outcomes and actual acceptance results for the checked revision. Detailed requirements remain in
specs; test descriptions and invocation remain with the suite. A test plan is not a second inventory
or a copy of the executable tests. Keep evidence in the project's established acceptance records.

## Maintenance

- Update tests with changed behaviour and add missing regression coverage directly to the suite.
  Tests must match the supported implementation before and after archive; they are not spec deltas.
- Retain stable scenario IDs where their meaning is unchanged. Record replacement/removal when
  requirements change; do not preserve obsolete expectations merely because an old change used them.
- Archive moves change artifacts, not the suite. Check relative references at their new depth.
  Historical run evidence describes the revision actually tested; it does not certify the current
  test version against an older revision. Record the code/test revision or equivalent artifact identity.
- Shared storage does not mean shared mutable data. Declare isolated fixtures/identities, setup and
  cleanup, external side effects and required permissions. Store no credentials or production data.
- One-off diagnostic scripts, logs, screenshots and builds belong in the project's temporary or
  artifact area. Promote a diagnostic into the suite only when it is intentionally maintained as
  a repeatable regression check. Do not mass-migrate archived material just to adopt this layout.

The parent and all delegated implementers follow the same ownership contract in
[sdd-integrations](../../content/rules/sdd-integrations.md#persistent-tests-independent-of-changes).
