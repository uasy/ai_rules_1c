---
name: openspec-roadmap
description: "Plan a large OpenSpec initiative as independently verifiable changes: create or revise a roadmap, reconcile dependencies and deferred scope, select the next ready step, or assess initiative completion. Not needed for a single ordinary change; never authorizes automatic execution of all steps."
---

# OpenSpec roadmaps

A roadmap coordinates several changes toward one user outcome. It is not a second task tracker,
a defect register, or permission to apply the whole initiative. Use the project's existing roadmap
conventions when present; otherwise use the distribution's `openspec/roadmaps/README.md` and
`openspec/roadmaps/template.md`. Resolve those in the target project, not a second vendor tree.
If the scaffold is absent, obtain it from the rules distribution's same paths; do not pretend
it is installed or create speculative initiatives just because this skill is available.

## Create or revise

1. Read project overrides and applicable SDD rules. Establish outcome, boundaries and initiative
   acceptance; ask about material scope/architecture decisions before drafting. Roadmaps with
   concrete 1C facts follow `content/rules/sdd-propose.md` evidence gates just like proposals;
   a high-level decomposition does not require inventing metadata or executing infobase checks.
2. Define coherent deliveries with stable IDs, observable results, dependencies and independent
   verification routes. Prefer a small usable slice over mechanical per-file/per-object splitting.
   Include required configuration, migration, permissions, integration and recovery work.
3. Check the dependency graph for missing IDs and cycles. Distinguish a delivered contract/stub
   from a live integration. Sequential work is the default; justify independent parallel scopes.
4. Name overall completion criteria and their evidence owners. Keep detailed requirements and
   DoD in linked changes, task checkboxes in tasks, run evidence in the established acceptance
   record. Do not copy those ledgers into the roadmap.
5. Reconcile linked proposals and roadmap rows. Any “later change” required for operation or
   acceptance becomes a step with dependencies in the same planning update; optional deferrals
   name a reason and reconsideration trigger. Preserve replaced IDs and their decision links.
   Revising approved requirements still needs the normal user-authorized change process.

## Select the next step

Inspect actual prerequisite delivery evidence and blockers, not just row ordering or archive
location. Report the eligible step, scope, verification route and unmet prerequisites. Draft its
proposal only within the requested planning scope, with a backlink to the roadmap and step ID.
Do not generate detailed proposals for all future steps or start implementation merely because
selection is unambiguous. Apply uses its normal approval, tooling and environment boundaries.

## Reconcile after delivery or archive

Verify the change's DoD and current evidence; update its row and active/archive link. A partial
archive is not a delivered result. Check proposal dependencies against the map, link resolution
after archival, and required work excluded from the change. Report discrepancies; do not silently
rewrite approved artifacts or mark prerequisites delivered to unblock the next step.

Before initiative completion, reconcile every required delivery and overall criterion, including
the integrated user path and operational readiness. Per-step automated verification may precede
an agreed final human acceptance, but does not replace it; a final human run does not waive the
steps' mandatory checks. Preserve the project's established location for acceptance decisions.
Deliver a concise readiness assessment with evidence links and exact remaining gaps.

This skill has no runner, scheduler or native slash command. Creating a roadmap installs no
framework and grants no permission to mutate GitLab, infobases, services or Git history.
