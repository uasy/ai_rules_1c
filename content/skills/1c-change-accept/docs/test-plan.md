# test-plan — the acceptance plan of a behaviour change

One plan per change, written from the approved requirements **before** implementation. With OpenSpec
it is `openspec/changes/<id>/test-plan.md`; in a project that does not use OpenSpec it is the same
content in the plan the user approved (or in the change's existing task file) — never a new
`openspec/changes/` folder.

## Table 1 — scenarios

| ID | Requirement | User goal | Actions | Expected result | Data / users / roles | Contexts | Owner | Prepare · readiness | Cleanup · recovery |
|---|---|---|---|---|---|---|---|---|---|
| S-01 | `specs/<domain>/spec.md` → Requirement: <name> | what the user wants to achieve | the steps in order | observable, specific, falsifiable | synthetic objects, users, roles, settings the scenario needs | positive / negative / boundary | who runs it: agent, tool, manual | how the data and the environment are prepared and how "ready" is proven | how data, settings and sessions are removed; what to do when the run breaks halfway |

- **ID** stays stable for the life of the change: the evidence record, `tasks.md` and `verify.md`
  refer to it. Renumbering a scenario hides that one was dropped.
- **Requirement** names the block the scenario proves; a scenario with no requirement, or a
  requirement with no scenario, is a gap to close before implementation.
- **Data / users / roles** is synthetic and owned: reuse an isolated project fixture and the
  project's own roles when they exist, and create only what is missing. Do not create configuration
  role **metadata** during acceptance — new metadata goes through the usual gates; an owned infobase
  and application test users may be prepared only through the project's verified workflow and within
  an authorized scope, never as a silent mutation. Where the project needs both, name **both**
  principals: the platform infobase account and the application user, and how each is created or
  reused. Name the **preparation identity** (who builds the fixture) and the **execution identity**
  (who runs the scenario) with the runner's login binding to the latter — readiness is an actual
  login as that identity with its role assignments, not "the service answers". Never touch production
  data or an identity you do not own; the ruleset creates no universal test users.
- **Contexts** states the positive case and the **relevant** negative or boundary case that must
  also hold (a refusal, an empty value, a wrong role, a locked object). A case that does not apply is
  marked `N/A` with the reason; an empty cell, or a happy path with no consideration of refusals, is
  a plan defect.
- **Prepare · readiness** must say how readiness is proven — the base is loaded, the fixture is read
  back, the execution identity is logged in — not just "prepare the base" or "the service answers".
- **Cleanup · recovery** covers both the normal end and a run that broke halfway: what the run
  created is removed, what it reused is restored (never deleted because the run touched it), and how
  a rerun starts from a known state.

## Table 2 — run evidence

| ID | Revision | Route · command | Expected | Actual | Status | Evidence |
|---|---|---|---|---|---|---|
| S-01 | <commit or artifact state> | <route> · `<command>` | <from table 1> | <what was observed> | `PASS` / `FAIL` / `BLOCKED-UNVERIFIED` / `WAIVED` | log/report path, or the waiver source |

- One row per scenario per run; the last run on the delivered revision is the one that counts.
- `FAIL` and `BLOCKED-UNVERIFIED` name the reproduction or the missing prerequisite.
- `WAIVED` records who waived, the scope and the scenario IDs; a missing tool or a disabled route is
  `BLOCKED-UNVERIFIED`.
- Cleanup proof is part of the evidence column (data removed, settings restored, sessions stopped).

## Reverse links — a test names its scenarios

Each test names the scenario IDs it covers (in its name, its README row or its header comment); a
test that maps to no planned scenario is flagged, not silently kept as "extra coverage". A list of
tests per scenario and a list of scenarios per test must both resolve.

## A compact example

The change is a fictional, small one: a catalog gets an extra attribute, and an existing report
reads it. No product names, no API. The plan is written before the code; the data is a fixture the
project already owns.

| ID | Requirement | User goal | Actions | Expected result | Data / users / roles | Contexts | Owner | Prepare · readiness | Cleanup · recovery |
|---|---|---|---|---|---|---|---|---|---|
| S-01 | `catalogs/item/spec.md` → Requirement: item code is mandatory | save an item the way the form does | open the item card, fill the name, leave the code empty, save | the card refuses to save and marks the code field | fixture `accept-items` (3 items), role `operator`; prepare as `admin`, execute as `operator` | empty code → refusal; filled code → saved | `1c-ui-testing` scenario `accept_item_code` | fixture loaded and read back (3 rows); login as `operator` shows the card | fixture rows deleted, role assignment restored; a broken run is resumed by reloading the fixture |

## Statuses and the DoD

`PASS` / `FAIL` / `BLOCKED-UNVERIFIED` / `WAIVED` are the DoD's `passed` / `failed` /
`blocked / unverified` / `waived by user`. Map them, do not invent a fifth word.

When the change has `verify.md` (`openspec-agents/docs/lifecycle.md`), the 🔴 / 🟢 / ⚪ ledger and the
verification decision live there and are reused as the evidence for this plan — do not write a
second, parallel record. A change without that artifact records the evidence in its own plan file.
