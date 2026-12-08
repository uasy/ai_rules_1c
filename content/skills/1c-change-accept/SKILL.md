---
name: 1c-change-accept
description: "Acceptance of a behaviour change: plan, run, evidence."
---

# Change acceptance

Acceptance answers one question: does the implemented behaviour do what the approved requirement
says, on the revision being delivered? It is evidence about behaviour — not a code fix, not a code
review and not a second task list.

## When it applies

- A **full-cycle behaviour** change — new or changed runtime behaviour — before delivery and before
  archive. That includes a metadata change whose effect a user can observe.
- Not for documentation, wording or policy work, and not for a quick-fix or docs-fix: those keep
  their own triage gates (`verification-policy.md`). Do not invent a UI check or a test user to make
  a prose change look accepted.
- **With OpenSpec:** the plan is `openspec/changes/<id>/test-plan.md`, the evidence record is
  `changes/<id>/verify.md` (`openspec-agents/docs/lifecycle.md`).
- **Without OpenSpec:** the same plan goes into the change's existing planning artifact — the plan
  the user approved, or the task/checklist the work already uses. Never create an
  `openspec/changes/` folder for a change that is not an OpenSpec change.
- Reuse the record that already exists. One change has one plan and one evidence record: a second
  ledger next to `verify.md` is a defect, not extra rigour.

## The plan — at the requirements, before implementation

Write it when the requirements are settled, before code and before tests: the format and the field
list are [`docs/test-plan.md`](docs/test-plan.md). Every scenario has a stable ID, the requirement it
proves, the user goal, the actions, the expected result, the synthetic data it needs, the users and
roles it runs as, its positive and negative contexts, who owns it, and how prepare, readiness,
cleanup and recovery work. A scenario whose data or role cannot be prepared is planned as
`BLOCKED-UNVERIFIED` with the missing prerequisite named — not dropped.

Data, users and roles come from an owned, isolated fixture or from the project's own roles, reused
rather than recreated; the plan names the **preparation** identity and the **execution** identity and
how the runner logs in as the latter. Acceptance does not create configuration role **metadata** —
new metadata goes through the usual gates. Preparation may create owned platform-infobase accounts and
application test users, but only through the project's verified workflow and within an authorized scope, never as
a silent mutation; where the project needs both, name **both** principals — the platform infobase
account and the application user — and how each is created or reused. A readiness line that only says
"the service answers" is not readiness.

Technical preparation an author cannot settle yet (how to reach a form, which attribute a step needs)
is agent research, not a question that asks the user to design the check.

## The run — on the revision being delivered

- Run the planned scenarios for real on the current revision, through an allowed route, and assert
  something meaningful: the expected result against the actual one, not "the command exited 0".
- Prove the environment as well as the behaviour: the prepared data existed, and the cleanup ran
  (data removed, settings restored, sessions and test clients stopped).
- Record per scenario: route and command, the state it covered, expected vs actual, and the evidence
  reference. Evidence is bound to the affected artefact and state: a change to them makes the rows
  stale, and a run whose artefact or environment no longer matches the delivered state does not
  count; a change elsewhere does not invalidate it.

## Verdict and readiness

Acceptance reports statuses; it does not approve the change. The change is **ready** only when every
required scenario is `PASS` or `WAIVED` by the user, the hard gates passed and the review ran.
Anything else is "not ready" with the open rows named — never a whole-change `PASS` while a plan row
is missing, unproven or `FAIL`.

- A missing plan row, or a scenario whose assertion cannot tell the expected result from a wrong
  one, is `FAIL`: a coverage or assertion defect, not "does not apply".
- `BLOCKED-UNVERIFIED` from preparation is an environment fact, not a product failure — say so and
  leave the behaviour unproven.
- A failed cleanup is recorded on its own (`Cleanup: FAIL`) and never rewrites the behaviour status;
  the change is not ready until the leftover is gone or the user accepts it.
- Freshness is local: an edit to the touched artefact or state invalidates the affected rows; an
  unrelated cosmetic commit does not invalidate evidence that never covered it.

## Statuses

| Status | Meaning |
|---|---|
| `PASS` | the expected result was observed on the delivered revision |
| `FAIL` | the actual result contradicts the requirement |
| `BLOCKED-UNVERIFIED` | the scenario could not run or could not observe its result; the missing prerequisite is named |
| `WAIVED` | the user waived this criterion; the source, scope and criterion IDs are recorded |

They map one-to-one onto the DoD wording — `PASS` → `passed`, `FAIL` → `failed`,
`BLOCKED-UNVERIFIED` → `blocked / unverified`, `WAIVED` → `waived by user`
(`verification-delivery.md`); the scenario status keeps its own spelling. Only the user waives; a missing tool, an unavailable
environment or `UI_TESTING=off` is `BLOCKED-UNVERIFIED`, never a waiver.

Automation is not mandatory: a planned, repeatable scenario may become a saved test, while a single
focused interactive check needs no suite. One behaviour does not require both a unit test and a UI
scenario — the plan says which check witnesses which scenario.

## Routes

- **Default:** a saved TestClient scenario through `content/skills/1c-ui-testing/SKILL.md` for the
  1C interface, and `content/skills/1c-test-debug/SKILL.md` for server-side checks. A project that
  has the skill and a test manager runs its own scenario rather than re-enacting it.
- **Alternative** — a vendor QA MCP suite or a browser/Playwright suite — only for an explicit
  project reason recorded with the plan (the project's rules name that route, or the behaviour needs
  it). A project that publishes only a web client uses the web route (`INFOBASE_PUBLISH_URL`), never
  a TestClient scenario.
- Authorization is unchanged and a route grants nothing: `UI_TESTING` decides whether and how much is
  checked, `TOOL_QA` / `TOOL_BROWSER` govern their own routes. `Dbg_Executor` runs with full rights —
  that is not user proof, and it is not UI confirmation of a user-visible criterion.
- One UI driver at a time per infobase and target client/port; never drive UI and debug the same
  infobase concurrently.

## Boundaries

- **Never weaken the plan, the test or the spec to reach green.** A scenario that fails stays `FAIL`
  or `BLOCKED-UNVERIFIED`; changing the requirement goes through the owner and `/opsx:update` when
  the change is an OpenSpec one.
- Acceptance **does not replace** the review (`verification-delivery.md → Soft gate C`) and does not
  start one: no automatic reviewer, no model gate, no extra agent. A reviewed design and a passing
  acceptance are two different pieces of evidence.
- Do not add coverage the plan does not require: no new framework, no browser run, no test users
  created "for completeness". Cleanup removes only what the run created — its test data and the test
  users it made — and restores the reused fixtures and role assignments; the ruleset creates no
  universal test users.
- A defect found here is reported to the parent with the reproduction; acceptance does not fix
  product sources.
