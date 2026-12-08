#!/usr/bin/env python3
"""Contract of the change-acceptance layer: skill, format, wiring and budgets.

The acceptance rules are prose, so the test pins the words that carry the contract —
the four statuses, the "no second ledger", "no reviewer", the default route and the
explicit-reason exception — and the files that must reference them. It also measures
the description budgets the same way `validate-rules.ps1` does, because a new skill
competes for the same 6144 bytes as every other one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "content" / "skills" / "1c-change-accept" / "SKILL.md"
PLAN = ROOT / "content" / "skills" / "1c-change-accept" / "docs" / "test-plan.md"
STATUSES = ("PASS", "FAIL", "BLOCKED-UNVERIFIED", "WAIVED")
SKILL_LIMIT = 300
SKILL_TOTAL_LIMIT = 6144

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if condition else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not condition:
        FAILURES.append(name)


def description(text: str) -> str:
    """The description block of a YAML frontmatter, as the budget validator reads it."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    parts: list[str] = []
    inside = False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
        if match:
            if inside:
                break
            if match.group(1) == "description":
                inside = True
                value = match.group(2).strip()
                if not re.fullmatch(r"[>|][+-]?", value):
                    parts.append(value)
            continue
        if inside:
            parts.append(line.strip())
    return " ".join(parts).strip().strip("\"'")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def flat(text: str) -> str:
    """One line, so an assertion is about wording and not about wrapping."""
    return re.sub(r"\s+", " ", text)


def main() -> int:
    print("=== change acceptance contract")
    check("skill exists", SKILL.is_file(), str(SKILL.relative_to(ROOT)))
    check("test-plan format exists", PLAN.is_file(), str(PLAN.relative_to(ROOT)))
    if not (SKILL.is_file() and PLAN.is_file()):
        return 1

    skill = read(SKILL)
    plan = read(PLAN)
    flat_skill, flat_plan = flat(skill), flat(plan)

    # --- the skill names one thing and fits the budget --------------------
    check("frontmatter name", re.search(r"(?m)^name:\s*1c-change-accept\s*$", skill) is not None)
    size = len(description(skill).encode("utf-8"))
    check(f"description within {SKILL_LIMIT} bytes", 0 < size <= SKILL_LIMIT, f"{size} bytes")
    total = sum(len(description(read(path)).encode("utf-8"))
                for path in (ROOT / "content" / "skills").glob("*/SKILL.md"))
    check(f"skill descriptions within {SKILL_TOTAL_LIMIT} bytes", total <= SKILL_TOTAL_LIMIT,
          f"{total} bytes")

    # --- the contract words ------------------------------------------------
    for status in STATUSES:
        check(f"skill names the status {status}", f"`{status}`" in skill)
    check("skill maps to the DoD vocabulary",
          all(word in skill for word in ("passed", "failed", "blocked / unverified", "waived by user")))
    check("acceptance is only for a full-cycle behaviour change",
          "full-cycle behaviour" in skill and "quick-fix or docs-fix" in skill)
    check("no OpenSpec folder without an OpenSpec change",
          "Never create an\n  `openspec/changes/` folder" in skill)
    check("evidence is bound to the affected artefact and state",
          "affected artefact and state" in flat_skill and "does not count" in flat_skill)
    check("prepare and cleanup are proven",
          "cleanup" in skill and "prepared data existed" in skill)
    check("no second ledger beside verify.md", "second ledger" in flat_skill)
    check("no weakening to green", "Never weaken the plan, the test or the spec" in skill)
    check("not a review replacement and no automatic reviewer",
          "does not replace" in skill and "no automatic reviewer" in skill)
    check("no product fixes by acceptance", "acceptance does not fix" in skill)
    check("no universal test users", "no universal test users" in flat_skill)
    check("cleanup removes only what the run created",
          "removes only what the run created" in flat_skill
          and "restores the reused fixtures" in flat_skill)
    check("default route is the project TestClient scenario",
          "saved TestClient scenario" in skill and "`content/skills/1c-test-debug/SKILL.md`" in skill)
    check("vendor route needs an explicit project reason",
          "explicit project reason" in flat_skill)
    check("web-only project never gets a TestClient scenario",
          "web client uses the web route" in skill)
    check("authorization unchanged", "`UI_TESTING` decides" in skill)
    check("full rights are not user proof", "not user proof" in skill)
    check("no concurrent UI driver", "One UI driver at a time" in skill)

    # --- the plan format carries every planned field ----------------------
    for field in ("ID", "Requirement", "User goal", "Actions", "Expected result",
                  "Data / users / roles", "Contexts", "Owner", "Prepare · readiness",
                  "Cleanup · recovery"):
        check(f"plan field: {field}", field in plan)
    for status in STATUSES:
        check(f"plan names the status {status}", status in plan)
    check("plan is written before implementation", "before" in plan and "implementation" in plan)
    check("plan reuses verify.md instead of duplicating it",
          "do not write a\nsecond, parallel record" in plan.lower()
          or "not write a\nsecond, parallel record" in plan)
    check("plan forbids inventing a change folder",
          "never a new\n`openspec/changes/` folder" in plan)

    # --- wiring: each rule points at the skill, none re-states QA-MCP-first ---
    sdd_propose = read(ROOT / "content" / "rules" / "sdd-propose.md")
    sdd_apply = read(ROOT / "content" / "rules" / "sdd-apply.md")
    sdd_integrations = read(ROOT / "content" / "rules" / "sdd-integrations.md")
    delivery = read(ROOT / "content" / "rules" / "verification-delivery.md")
    routes = read(ROOT / "content" / "rules" / "ui-testing-tools.md")
    env = read(ROOT / "content" / "rules" / "dev-standards-env.md")
    changes = read(ROOT / "openspec" / "changes" / "README.md")
    lifecycle = read(ROOT / "content" / "skills" / "openspec-agents" / "docs" / "lifecycle.md")

    check("propose requires the plan at the requirements",
          "`test-plan.md`" in sdd_propose and "1c-change-accept/docs/test-plan.md" in sdd_propose)
    check("apply ties evidence to the artefact and state",
          "invalidates only the affected rows" in
          read(ROOT / "content" / "rules" / "sdd-apply.md"))
    check("non-OpenSpec plan is scoped to behaviour changes",
          "A full-cycle **behaviour** change without OpenSpec" in sdd_integrations
          and "needs no scenario plan" in sdd_integrations)
    check("DoD vocabulary is blocked / unverified",
          "blocked / unverified" in plan and "blocked-unverified" not in plan)
    check("apply runs the plan and accepts before archive",
          "1c-change-accept/SKILL.md" in sdd_apply and "before delivery and before archive" in sdd_apply)
    check("non-OpenSpec keeps the plan without a change folder",
          "never creates an `openspec/changes/` folder" in sdd_integrations)
    check("delivery counts the acceptance run as the evidence",
          "the acceptance run (`1c-change-accept`)" in delivery
          and "the accepted plan" not in delivery)
    check("delivery no longer routes QA MCP first", "QA MCP first" not in delivery)
    check("route order defaults to the project scenario",
          "Saved TestClient scenario (`1c-ui-testing`)** — the default" in routes)
    check("route order keeps QA MCP behind a project reason",
          "only for an explicit project reason" in routes)
    check("route order honours a web-only project", "web-only publication" in routes)
    check("env policy agrees on the default route", "saved TestClient scenario" in env)
    check("changes README lists the plan artifact", "`test-plan.md`" in changes)
    check("changes README lists the record", "`verify.md`" in changes)
    readme = read(ROOT / "README.md")
    check("README no longer calls QA MCP the main UI route",
          "Основной путь UI-проверок — **QA MCP**" not in readme
          and "сохранённый сценарий TestClient" in readme)
    check("lifecycle points at the canonical format",
          "1c-change-accept/docs/test-plan.md" in lifecycle)
    check("lifecycle maps the statuses", "`BLOCKED-UNVERIFIED`" in lifecycle)

    # --- the change adds no agent and no framework ------------------------
    check("no agent was added",
          not list((ROOT / "content" / "agents").glob("*change-accept*")))
    check("no framework is required",
          "no new framework" in skill.lower() or "no framework" in skill.lower())
    check("no aggregate pass verdict",
          "never a whole-change `PASS`" in skill and "does not approve the change" in skill)
    check("ready needs every required row, the gates and the review",
          "ready** only when every" in skill and "the review ran" in skill)
    check("coverage gap or weak assertion is FAIL",
          "coverage or assertion defect" in skill)
    check("blocked preparation is not a product failure",
          "not a product failure" in skill)
    check("cleanup failure has its own status",
          "`Cleanup: FAIL`" in skill)
    check("freshness is local, not global",
          "Freshness is local" in skill)
    check("fixtures are reused, not recreated",
          "reused" in skill and "owned, isolated fixture" in skill)
    check("no configuration role metadata is created during acceptance",
          "does not create configuration role **metadata**" in skill)
    check("both principals are named when the project needs them",
          "platform infobase account and the application user" in flat_skill)
    check("preparation is not a silent mutation",
          "never as a silent mutation" in flat_skill)
    check("reused fixtures are restored, not deleted",
          "what it reused is restored" in flat_plan and "never deleted" in flat_plan)
    check("contexts allow a justified N/A",
          "marked `N/A` with the reason" in plan)
    check("preparation and execution identities are named",
          "preparation** identity" in skill and "execution** identity" in skill)
    check("readiness is an actual login", "is not readiness" in flat_skill)
    check("automation is not required for one interactive check",
          "no saved automation is required for one check" in flat(routes))
    check("plan example is concrete",
          "accept_item_code" in plan and "fictional" in plan)
    check("reverse test to scenario links", "Reverse links" in plan
          and "test that maps to no planned scenario" in plan)
    check("implementer keeps tester ownership",
          "the plan and the evidence are the tester's" in
          read(ROOT / "content" / "agents" / "openspec-implementer.md"))
    check("delivery has no dangling review reference",
          "the review below" not in delivery and "the review above" not in delivery)
    check("delivery still requires the final review",
          "the final review ran" in flat(delivery))
    check("UI_TESTING sentence is not duplicated",
          env.count("`UI_TESTING` decides **whether** and **how much** is checked") == 1)
    check("propose does not force a plan on docs-fix or quick-fix",
          "Docs-fix, policy wording and quick-fix do not write a plan" in sdd_propose)
    check("propose route starts with our own skill",
          sdd_propose.index("1c-ui-testing") < sdd_propose.index("1c-business-tests"))
    check("changes README route starts with our own skill",
          changes.index("1c-ui-testing") < changes.index("1c-business-tests"))
    check("debug skill keeps Gate 3a read-only",
          "Gate 3a itself stays read-only" in
          read(ROOT / "content" / "skills" / "1c-test-debug" / "SKILL.md"))
    check("UI skill does not delete a reused role",
          "never deleted because a run touched it" in
          read(ROOT / "content" / "skills" / "1c-ui-testing" / "SKILL.md"))
    check("openspec README route starts with our own skill",
          read(ROOT / "openspec" / "README.md").index("1c-ui-testing")
          < read(ROOT / "openspec" / "README.md").index("1c-business-tests"))
    check("AGENTS.md routes a behaviour change to the plan before code",
          "a behaviour change plans acceptance first (`1c-change-accept`)"
          in read(ROOT / "AGENTS.md"))

    print(f"\n=== sdlc acceptance: {len(FAILURES)} failure(s) ===")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
