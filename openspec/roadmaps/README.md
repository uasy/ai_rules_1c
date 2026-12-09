# Roadmaps — initiatives spanning several changes

Use a roadmap when a user outcome needs several independently verifiable deliveries or
coordination of dependencies, integration and rollout. A single ordinary change needs no roadmap.
This is a distribution convention, not a required OpenSpec CLI artifact or a native slash command.

## Ownership and scope

A roadmap owns the initiative's outcome, scope, delivery graph and overall completion criteria.
Each linked change owns its approved requirements, design, tasks and DoD. Current specifications
remain in `../specs/`; defects and reporter communication use the project's issue tracker.
Do not copy task lists or per-run test evidence into the roadmap.

Start with [template.md](template.md), saved as `<initiative>.md`. The template is not an initiative.
Use stable step IDs; additions may use new IDs without renumbering existing references.
Each step names a coherent delivery, dependencies, a verification route, a change link when created,
and an evidence-backed state. One step normally maps to one change; explain splits or mergers.

## Decomposition and maintenance

- A step must be verifiable without unfinished successor steps. Name a fixture, contract check or
  approved stub where necessary; stub evidence does not prove a live external integration.
- Split by coherent deliverable, not mechanically by file or metadata object. A small vertical slice
  may include metadata, behaviour and a minimal usable interface. Never split away mandatory safety
  or data-integrity work just to make a step smaller.
- Dependencies must exist, be acyclic and agree with linked proposals. Before starting a step,
  verify prerequisites are delivered and usable, not merely listed or implemented. An early contract
  or approved fixture may itself be a delivered prerequisite; it does not waive later integration.
- Sequential execution is the simple default. Parallel work needs independent scopes, ready
  dependencies and the project's delegation rules; a roadmap grants no execution authorization.
- Before creating a proposal, reconcile its scope and dependencies with its roadmap row. Create
  detailed artifacts for the next authorized step, not speculative full proposals for every row.
- Work excluded as a later change but necessary for the initiative's operation or acceptance must
  become a dependency-bearing roadmap step in the same planning update. Truly optional work may
  remain deferred, with a reason and a condition for reconsideration.
- Approved change requirements are not rewritten through a roadmap edit. Follow the normal change
  approval process, then reconcile the roadmap and affected proposals. Preserve traceability when
  replacing a step; do not silently delete it or reuse its ID.
- After archive, update the change link and state, and check relative links at their new depth.
  Historic delivered scope stays distinguishable from later work that revises it.

## Completion and evidence

Use `planned`, `ready`, `in-progress`, `blocked`, `delivered`, `cancelled` for step states. `ready`
requires satisfied dependencies and an executable verification route; `delivered` requires the
change's verified DoD, with any permitted explicit waivers visible through its evidence link.
Record a blocked reason or cancellation/replacement decision, not a fictitious successful result.
Archive location alone is not delivery evidence; partial archived work remains blocked/incomplete.

The initiative is complete only when its required deliveries and overall criteria are satisfied:
end-to-end integration, data migration, configuration/credential entry, permissions, operational
readiness and recovery where applicable. Name an owner and evidence source for each criterion.
All rows being delivered does not alone prove the user's outcome works. Record remaining external
or manual checks and user decisions explicitly; waivers never bypass mandatory safety gates.

Per-step automated acceptance and final human acceptance are separate policies. An agreed final
human run does not waive each step's DoD or turn missing evidence into a pass. Respect an existing
project location for acceptance decisions; do not duplicate or relocate it without approval.

Load the `openspec-roadmap` skill to create, revise, select the next step or reconcile completion.
