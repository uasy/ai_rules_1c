# Changes — active proposals

This folder contains in-flight change proposals. Each change is isolated in
its own sub-folder.

## Layout of a single change

```
changes/<change-name>/
├── proposal.md   # why this change exists, scope, approach
├── design.md     # technical decisions and architecture (optional)
├── tasks.md      # implementation checklist with checkboxes
├── test-plan.md  # acceptance scenarios and run evidence (full-cycle behaviour changes)
├── verify.md     # verification record: decision, runs, test-plan compliance (optional)
└── specs/        # delta specs, mirroring the layout of ../specs/
    └── <domain>/
        └── spec.md
```

## Test ownership

Persistent executable tests, reusable fixtures and test helpers live in the project's shared
suite, not in this change or its archive. Without an existing suite convention, use
[`openspec/tests/<capability>/`](../tests/README.md). Do not duplicate or relocate an existing suite.
The change's `test-plan.md` links scenario IDs and requirements to those canonical tests and
records evidence for the checked revision. Update the shared tests with the implementation;
archive only the change artifacts and check their links at the new depth. Temporary diagnostic
scripts and disposable run artifacts follow the project's temporary-storage policy.

## Roadmap-linked changes

When this change belongs to a [roadmap](../roadmaps/README.md), its proposal links back to the
initiative and stable step ID. Before proposing or applying, reconcile scope, dependencies and
verification readiness with the map. Required follow-up work must not disappear into “out of
scope”: track it as a roadmap step. After archive, update the roadmap link and evidence-backed
state; completing a change does not by itself establish initiative acceptance.

## Delta spec format

Delta specs use three top-level sections to describe changes relative to the
current state of `../specs/<domain>/spec.md`:

```markdown
# Delta for <domain>

## ADDED Requirements

### Requirement: <name>
...

## MODIFIED Requirements

### Requirement: <name>
... (replaces existing requirement of the same name)

## REMOVED Requirements

### Requirement: <name>
(why it is being removed)
```

When the change is archived (`/opsx:archive` or `openspec archive`):

- ADDED requirements are appended to the main spec.
- MODIFIED requirements replace the existing version.
- REMOVED requirements are deleted from the main spec.

The change folder is then moved to `archive/<YYYY-MM-DD>-<change-name>/`.

## Standard artifacts

| File | Purpose |
|------|---------|
| `proposal.md` | The "why" and "what" — captures intent, scope, and approach. |
| `specs/` | Delta specs (ADDED / MODIFIED / REMOVED requirements). |
| `design.md` | The "how" — technical approach and architecture decisions. Optional but recommended for non-trivial changes. |
| `tasks.md` | Implementation, testing, review and DoD reconciliation tasks with `- [ ]` checkboxes and evidence. |
| `test-plan.md` | The acceptance plan of a full-cycle behaviour change: scenario IDs, requirement links, expected results, data/users, prepare and cleanup — format in [`1c-change-accept/docs/test-plan.md`](../../content/skills/1c-change-accept/docs/test-plan.md). Written before implementation. |
| `verify.md` | The verification record written from a full run (`openspec-agents/docs/lifecycle.md`); its rows are the acceptance evidence, so no second ledger is written. |

## Definition of Done for full-cycle changes

`proposal.md` contains `## Definition of Done`: criterion IDs linked to
delta requirements/scenarios, applicable gates, agent-executed behavioural checks,
and final review. Each delta requirement carries its verification method and
expected outcome inside the requirement block (see the
[spec template](../specs/README.md)). Specify required test data/environment.

The acceptance plan follows the [development and test environment](../README.md#development-and-test-environment):
include standalone-server readiness, application of the revision under test and publication
availability for checks that use it.

For a full-cycle behaviour change the scenario plan above is required, and acceptance runs before delivery and archive (`content/skills/1c-change-accept/SKILL.md`); a project that does not use OpenSpec keeps the same plan in its own approved plan instead of creating a change folder. Acceptance/regression scenarios are optional for a non-behaviour change and required for a runtime-behaviour one, where the plan above is written before implementation. The default route is the project's own: a saved TestClient scenario
(`content/skills/1c-ui-testing/SKILL.md`), with server steps through
`content/skills/1c-test-debug/SKILL.md`, or the suite the project already runs. Persistent reusable
suites (`content/skills/1c-business-tests/SKILL.md`, `content/skills/1c-ui-regression/SKILL.md`) are
an alternative for an explicit project reason and remain optional: a verified project runner,
the applicable authorization and the `UI_TESTING` policy apply. The agent still confirms outcomes
within the cycle through supported infobase or UI checks.

Map every criterion to a verification task, for example:

```markdown
## 2. Verification and completion
- [ ] 2.1 Execute the planned behavioural scenarios through an allowed method for DoD-1; compare actual results with the linked expectations.
- [ ] 2.2 Run applicable validation gates on the final artifacts (DoD-2).
- [ ] 2.3 Review requirements, correctness, regressions, security and test coverage; resolve blocking findings (DoD-3).
- [ ] 2.4 Reconcile all DoD criteria with current evidence before declaring apply complete.

## Verification evidence
- DoD-1: <passed / failed / blocked / unverified / waived by user>; <artifact state>; <check, expected vs actual outcome, report/log>.
```

Testing and review are required unless explicitly waived by the user. Record
the waiver's source, scope and criterion IDs in both DoD and the task; never
label it a passed check. Missing tools, an unavailable test environment or
`VERIFICATION_DEPTH=lite` do not waive either obligation. Browser testing and
reviewer subagents retain their separate execution policies.

`apply` continues through verification and fixes; all checked implementation
tasks or CLI `all_done` do not prove DoD. Failed, stale or unavailable required
evidence leaves the change incomplete. Archive readiness uses the same DoD
evidence. Details: [`sdd-integrations.md`](../../content/rules/sdd-integrations.md).

See the [parent `README.md`](../README.md) for the full workflow and the
recommended slash commands.
