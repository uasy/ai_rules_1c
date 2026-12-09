# Third-party notices — `1c-metadata-manage`

This skill vendors tool scripts from a third-party project. The notice below is
reproduced as the licence requires; it applies to the vendored files listed here
and travels with every copy of this skill, including installed ones
(`<tool>/skills/1c-metadata-manage/NOTICE.md`).

## Nikolay-Shirokov/cc-1c-skills

- Upstream: <https://github.com/Nikolay-Shirokov/cc-1c-skills>
- Pinned commit: `29a3a9e46c6ecaa6d2d2baf4c00b8a7dc511a89e` (2026-11-26)
- PowerShell `skd-compile` script only: [`8c30363`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/8c303630d5d08685e03a5b961bf137cae082ada3) (2026-11-29). Use this revision as the next merge base for this script.
- PowerShell `role-compile` and `role-edit` scripts only: [`44e9bbd`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/44e9bbddda00dbb2e965a6a770221a50332c43cd) (2026-11-29). Use this revision as the next merge base for these two scripts.
- PowerShell `cfe-patch-method` and `subsystem-edit` scripts only: [`8656a98`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/8656a9885c5d7739b69c8016a48664194ffeab5b) (2026-11-30). Use this revision as the next merge base for these two scripts.
- PowerShell `cfe-borrow`, `meta-edit` and `skd-edit`, plus Python `meta-edit`, only: [`168f10a`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/168f10af75647d7832998384e876196c007643b5) (2026-12-02). Use this revision as the next merge base for these four files.
- PowerShell `cf-validate`, `cfe-validate`, `epf-validate`, `form-validate`, `interface-validate`, `meta-validate`, `mxl-validate`, `role-validate`, `skd-validate`, `subsystem-validate`, `add-template` and `xdto-validate`, plus Python `meta-validate`, only: [`8b65398`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/8b65398b696658ea26d41dcf1cc21eaba75b42d8) (2026-12-05). Use this revision as the next merge base for these thirteen files.
- Upstream reviewed through [`6083b02`](https://github.com/Nikolay-Shirokov/cc-1c-skills/commit/6083b0202bdebf5ffb88725451aedf83244c415f) (2026-12-08): no vendored file changed, the merge bases above stay (`docs/CHANGELOG.md` → `db-manage.md` → "Upstream review 2026-12-08").
- Licence: MIT

Vendored under `tools/`, with local modifications documented in each file's
header and in `docs/`:

**Hardened metadata Python entry points, all vendored from the pinned commit above.**
Each was taken from that immutable commit, not from a moving `HEAD`, and each
carries its downstream deltas in its own file header:

- `tools/1c-form-scaffold/scripts/remove-form.py` — Python runtime of
  `form-remove`. Downstream deltas: input validation (1C identifiers, no
  traversal / separators / UNC / symlinked targets), the `-DryRun` / `-Force`
  safety gate, path containment anchored at `-SrcDir` (a symlink or junction on
  any component of the chain is refused before the first mutation), a
  transactional mutation path whose quarantine is discarded only after every
  payload is verifiably back or the transaction has committed, and
  byte-preserving `ChildObjects` editing. Upstream did not change this file between
  `2e75b0f` and `4fc37e1` (v1.11). From upstream only the reference check of
  93d9511a is taken — full-reference matching
  (the old `Form.<Name>` tail match blanked other objects' and `CommonForm` slots)
  and a scan of the rest of the configuration — plus case-insensitive parameter
  names; cleaning foreign references is the separate `-CleanReferences` switch
  inside the same transaction, where upstream's `-Force` does it implicitly.
- `tools/1c-template-manage/scripts/remove-template.py` — Python runtime of
  `template-remove`, same version as its `.ps1` peer (v1.9). Downstream deltas: the
  hardening the vendored `remove-template.ps1` also carries over the canonical
  `cc-1c-skills` script (preflight parse, so a parse failure cannot leave a
  half-removed tree; a refusal when the template is not registered in
  `ChildObjects`; an atomic root-XML write through a temporary file; the `-DryRun` /
  `-Force` safety gate — the canonical script deletes unconditionally and accepts
  neither flag), plus the shared vendor-support guard
  (`tools/_shared/support_guard.py`), which the `.ps1` does not have. Pinned by
  `tools/tests/python-ports-regression.py`.
- `tools/1c-form-compile/scripts/form-compile.py` — Python runtime of
  `form-compile`, synced at `4fc37e1` (v1.244). Downstream deltas: one event
  normalizer for all three DSL spellings (`events`, `on` + `handlers`, standalone
  `handlers`), an explicit non-zero refusal when two spellings are given at once
  or when a `handlers` key is absent from `on`. An event the element does not
  have is upstream's report: an error on an 8.3 form (the form is not written)
  and a warning on 8.5. `.dev.env` support guard, fail closed; from-object
  document choice forms get `ChoiceMode`, the document item preset writes
  `AutoTime` / `UsePostingMode` / `RepostOnWrite` (also when the preset file is
  absent) in Configurator order, `Description` is bound only when
  `DescriptionLength > 0`, and a missing `Configuration.xml` is reported instead
  of assuming 2.17. `null` inside an `events` object is an error (a convention
  name is a list; unbind is `form-edit` only). The handler suffixes (`OnEditEnd` →
  `ПриОкончанииРедактирования`, `Selection` → `Выбор`, `DragEnd` →
  `ОкончаниеПеретаскивания`) and the closed form-property enum sets are upstream's
  since the event catalog (052ee035) and the XSD enum normalization (7c1a3318).
- `tools/1c-form-scaffold/scripts/form-add.py` — Python runtime of `form-add`,
  the managed-form scaffolder. Downstream deltas: `.dev.env` support guard via
  `tools/_common/dev_env.py`, and XML escaping of the user-supplied `-FormName` /
  `-Synonym` in the generated descriptor (upstream interpolates them verbatim, so
  an ordinary `A & B` produced a descriptor no parser accepts); `-FormName` must be
  a 1C identifier. Synced at `4fc37e1` (v1.35); the information register's record
  form with main attribute `Запись` is upstream's now (`-Purpose Record`, the
  register's primary form).
- `tools/1c-meta-edit/scripts/meta-edit.py` — Python runtime of `meta-edit`,
  upstream base v1.77 (`4fc37e1`). Downstream deltas: `add-form` and
  `add-template` are refused before any mutation (exit 2) and redirected to
  `form-add` / `add-template`, in every key spelling the dispatcher itself
  accepts and across the whole definition; the auto-validator is resolved under
  the downstream directory names (`1c-meta-validate`, and for an external data
  processor or report the Python `1c-epf-validate/scripts/epf-validate.py` run
  under the same interpreter, no PowerShell host needed), a missing validator is
  a refusal raised *before* the edit is written, `-NoValidate` is the single
  explicit opt-out, and the validator's exit code propagates instead of being
  discarded; the support guard reads `.dev.env` `SUPPORT_GUARD` first and fails
  closed on an unreadable support state.
- `tools/1c-meta-validate/scripts/meta-validate.py` — Python runtime of
  `meta-validate`, synced at `8b65398` (v1.50). Downstream deltas, the same in
  both runtimes: checks 6a–6d — a `ChildObjects/Form` registration must be a
  scalar reference (6a), it must resolve to `Forms/<Name>.xml` on disk (6b), that
  descriptor must parse as XML (6c), and the name it declares must be the name
  that was registered (6d); required and exactly named GeneratedTypes (2);
  default-form roles (6f, on top of upstream check 20); `Description` / `Code`
  bindings (6g, 6h); case-insensitive name uniqueness shared by attributes,
  tabular sections, dimensions, resources, addressing attributes and accounting
  flags (8); information-register forbidden properties (12) and export-folder
  type names (16a). Format versions follow upstream check 24; the former local
  1e / 6e are retired.
- `tools/_common/dev_env.py` — not upstream code: the Python peer of the local
  `DevEnv.ps1`, so both runtimes read project parameters from `.dev.env`.
- `tools/_common/metadata_refs.py` — not upstream code: the Python reference-scanning
  engine behind `meta-remove.py`, `meta-copy.py` and `meta-rename.py`, written from the canonical
  tables and scan/rewrite rules of `tools/_common/MetadataReferences.ps1` (b02dde9).
  Its local fixture evidence does not establish PowerShell-runtime or live-platform parity.
- `tools/_common/foreign_hint.py` — not upstream code: the shared foreign-root hint of the
  Python validators, the same canonical body the upstream duplicates in every
  `*-validate.ps1`.
- `tools/_common/MetadataAddress.py` and `tools/_common/Invoke-1CEdit.py` —
  not upstream code: Python peers of the local `MetadataAddress.ps1` /
  `Invoke-1CEdit.ps1`, so logical addressing and the preview wrapper work on a
  Linux / macOS install for every tool that ships a `.py` runtime.

The other `.py` files under `tools/` are maintained in this repository at the
versions of their `.ps1` peers. The shared support guard
(`tools/_shared/support_guard.py`) protects the entry points that import it;
`form-add.py` and `form-compile.py` keep their own inline copies with the
canonical `.v8-project.json` (`editingAllowedCheck`) fallback, so a guard answer
is not transferable between tools. `form-edit.py` is a full v1.60 port of its
`.ps1` peer (bullet below). The shared guard
treats an existing `ParentConfigurations.bin` that cannot be read or parsed as an
unknown state: `SUPPORT_GUARD=deny` refuses before the write, `warn` prints an
explicit warning and continues, `off` proceeds deliberately; the read-only status
reports `состояние поддержки не определено: <reason>` instead of claiming no
support, while a file of 32 bytes or less still means vendor support was removed.
These also carry the XML-layout fix the PowerShell writers have:

- `cf-edit.py`, `cfe-borrow.py`, `subsystem-compile.py`, `subsystem-edit.py`,
  `interface-edit.py`, `form-edit.py`, `add-help.py`, `add-template.py` — keep the
  target file's CRLF / LF style when rewriting an existing XML file, and never
  write the indentation they insert as a literal `&#13;` (lxml normalises CRLF
  to LF on parsing and serialises an inserted CR as `&#13;`). Shared helper: `tools/_shared/xml_eol.py`, not upstream code.
  `add-template.py` also accepts the object's XML path in `-ObjectName`, as the
  downstream `add-template.ps1` does.
- `form-edit.py` — a full **v1.60** Python port of `form-edit.ps1` v1.60. Element
  output goes through the private sibling
  `tools/1c-form-edit/scripts/_form_emit_bridge.py`, which drives the Python
  emitters of `form-compile.py` (neither canonical file is modified) with a
  snapshot/restore of the compiler globals, a `deepcopy` of the definition,
  ids/names seeded from the current `Form.xml`, and the same tag-order / enum
  post-processing — so element subtrees are byte-identical with `form-compile`
  (`tools/tests/form-emit-bridge-parity.py`). Attributes, commands, parameters,
  the form sections (properties, conditional appearance, command interface,
  excluded commands), events with `Module.bsl` handler stubs, module renames and
  extension forms live in the same entry point. Local additions kept:
  `removeElements` / `removeCommands` are a compatibility spelling of the
  canonical `remove` operations (same plan check, nothing written on refusal),
  and a new element `Events` section goes before the element's `ChildItems`, as
  `form-edit.ps1` does.
  Four private siblings sit in the same directory, and their provenance differs:
  `_form_emit_bridge.py` and `_form_bsl.py` are **ported canonical logic**
  (the emitter bridge, and the BSL scanner/outline of `Get-BslScan` /
  `Get-ModuleOutline`); `_form_events_catalog.py` is the event catalog **copied
  once** from `form-edit.ps1`, with a static drift test that re-reads the frozen
  PowerShell source; `_form_write_tx.py` is **local-only** (the bounded two-file
  transaction for `Form.xml` and `Form/Module.bsl` — staged replace, restore on
  failure, `.recover` artifact when the restore itself fails; bounded, not
  crash-atomic). Coverage is pinned by `tools/tests/form-edit-*.py` plus the
  shared guard and decompile suites; it does not certify a PowerShell host or a
  live platform run.
- `cf-edit.py`, `interface-edit.py`, `subsystem-compile.py`, `subsystem-edit.py` —
  auto-validation calls the sibling validator. The PowerShell peers look for
  `../../<validator>/scripts/<validator>.ps1`, which does not exist in this layout,
  so their auto-validation is skipped.

This notice also covers `scripts/overlay-grid.py` of the `img-grid-analysis`
skill, which is derived from the same project.

All of them are pinned by `tools/tests/python-ports-regression.py` (an LF and a
CRLF run per tool).

`tools/1c-form-decompile/scripts/form-decompile.py` — Python port of the vendored
`form-decompile.ps1` v0.160 (listed with the PowerShell tool scripts below). It
produces the same draft DSL JSON without a PowerShell host and keeps the canon's
fail-fast inputs (missing file 1, a root other than `<Form>` 2, an unsupported
Ring-3 construct 3). The **draft** caveat stands: roundtrip is not guaranteed.
Contract checks: `tools/tests/form-decompile-python-regression.py`.

**Four local web ports**, derived from the existing vendored PowerShell
publication layout rather than copied from upstream Python:

- `tools/1c-web-ops/scripts/web-publish.py` — publication creation/update.
- `tools/1c-web-ops/scripts/web-info.py` — publication and process status.
- `tools/1c-web-ops/scripts/web-stop.py` — scoped managed-process shutdown.
- `tools/1c-web-ops/scripts/web-unpublish.py` — preview and guarded removal.
- `tools/1c-web-ops/scripts/web_common.py` — shared local implementation:
  standalone Apache, loopback binding, no downloads, path/ownership checks and
  rollback on failed publication updates; since 2026-11-01 it also publishes
  extension web services (`<ws publishExtensionsByDefault>`) and anchors a
  relative `-InfoBasePath` at the `.dev.env` root, as the PowerShell scripts do.
  Runtime differences are documented in `docs/web-manage.md`; offline checks are
  in `tools/tests/web-python-regression.py` (and, for the PowerShell scripts,
  `tools/tests/web-ops-regression.ps1`) in the ruleset source.

**Local Python ports of upstream b02dde9 PowerShell commands:**

- `tools/1c-meta-copy/scripts/meta-copy.py` and `tools/1c-meta-rename/scripts/meta-rename.py` —
  local Python implementations of the canonical copy/rename workflows. The shared
  `tools/_common/metadata_operations.py` is local Python orchestration, not a copied upstream
  Python file; `tools/_common/metadata_refs.py` provides reference matching and rewriting.
  Copy recovery is best-effort; rename rolls back failed moves but reports completed stages
  after reference-write errors, rather than promising a whole-dump transaction. Focused evidence:
  `tools/tests/meta-copy-rename-python-regression.py`.
- `tools/1c-db-ops/scripts/db-fetch.py` and
  `tools/1c-cfe-manage/scripts/cfe-update-from-bin.py` — local Python implementations of the
  canonical staged dump / binary-extension workflows. Focused evidence:
  `tools/tests/db-fetch-cfe-bin-python-regression.py`, with mocked child processes.

These are fixture-tested contracts, not PowerShell-runtime comparisons or certification against a
live 1C platform. External 1C binaries remain prerequisites for real database operations.
`tools/_common/WindowsFs.ps1` still has no Python twin: Windows directory-lock retries, Restart Manager
diagnostics and CRT formatting are not made portable by these ports; Python uses native filesystem
operations and argv lists. The four command peers are listed in `PORTED_COMMANDS` in
`tools/tests/python-ports-regression.py`; its repository inventory still uses tracked files so unrelated
untracked work in progress is not counted as shipped.

Python peers of the commands added by the `4a8f523` upstream sync are vendored and maintained in this
repository as well. Five are parity-tested ports — `tools/tests/python-ports-regression.py` compares both
runtimes when a PowerShell host is available and skips that comparison under `--python-only`, which is how
the acceptance run executed. Those five are `hygiene-check.py`, `db-cfe-admin.py`, `role-edit.py`,
`v8-xsd-fetch.py`, `meta-decompile.py` (canonical v0.71; its header carries the PS-derived attribution, the
static audit mapped every implemented key and branch, and all 38 metadata types are parsed — an auxiliary
file that cannot be parsed is a refusal, never a silent empty draft). No live PowerShell host or 1C platform
run is claimed. Two peers are narrower than
their `.ps1` and say so in their own header — never a claim of the full `.ps1` contract:

- `tools/1c-cfe-manage/scripts/cfe-transfer.py` — port of `cfe-transfer.ps1` v1.61: `-Mode check` over
  object metadata, BSL modules and form changes, and `-Mode transfer` for own objects of every supported
  kind and the own children of borrowed owners (the registration shape follows the source — inline stays
  inline, a scalar reference stays scalar). The write is one staged transaction with a best-effort
  rollback: every written target is restored from a backup on a caught failure, and backups are retained
  when a restore itself fails — not a crash-atomic journal. One local diagnostic differs: an explicitly
  selected adopted child is reported as MANUAL instead of the `.ps1`'s "no entry"; both write nothing. No
  PowerShell-host run and no live 1C platform run are claimed. Private helpers: `_cfe_transfer_*.py` in the
  same directory; scope — `docs/cfe-manage.md`.
- `tools/1c-mxl-render/scripts/mxl-render.py` — **not** a port of the GDI+ renderer: an own approximate
  backend (SVG + a preinstalled headless Chrome/Chromium) with browser text metrics, so the PNG is a sketch
  and visual parity with the Windows output is not verified.

Their shared attribution base is unchanged: the vendored commands keep the original MIT text and wording of
this notice. The upstream pin is not to be advanced without re-running
`tools/tests/python-ports-regression.py` and re-recording the deltas here.

- the PowerShell tool scripts under `tools/` synced from the same upstream
  (per-tool versions and local changes: `docs/CHANGELOG.md`, section "Upstream
  sync 2026-11-27 (29a3a9e)"), including `tools/1c-cfe-manage/scripts/cfe-transfer.ps1`
  (`cfe-transfer` v1.61, adapted to `.dev.env` `SUPPORT_GUARD` / `NEW_OBJECT_POSITION`,
  fail-closed `ParentConfigurations.bin`, downstream `1c-*` sibling validator paths and
  cross-platform `pwsh`), `tools/1c-meta-decompile/scripts/meta-decompile.ps1`
  (`meta-decompile` v0.71) and `tools/1c-form-decompile/scripts/form-decompile.ps1`
  (`form-decompile` v0.160), and the tools first vendored at `2e75b0f`:
  `tools/1c-role-edit/` (`role-edit`), `tools/1c-db-ops/scripts/db-cfe-admin.ps1`
  (`db-cfe-admin`) and `tools/1c-v8-xsd-fetch/` (`v8-xsd-fetch`). Copies of
  shared functions across these scripts are held together by
  `tools/tests/vendored-drift.ps1` in the ruleset source.
- local PowerShell-only deltas of 2026-11-08 (carrying extension changes onto a
  new vendor dump of format 2.21), each also described in the file's header:
  `tools/1c-meta-edit/scripts/meta-edit.ps1` — operation `import-attribute`
  (`-SourceFile`, native `<Attribute>` with its uuid, refusals before the write,
  byte-level no-op on a repeat, original bytes restored when the validator
  fails); `tools/1c-form-scaffold/scripts/form-add.ps1` — switch
  `-RegisterExisting` (registration of a ready form only);
  `tools/1c-form-edit/scripts/form-edit.ps1` and
  `tools/1c-form-compile/scripts/form-compile.ps1` — the `input` key
  `autoEditMode` (`<AutoEditMode>`, `Emit-Input` / `Emit-Element` changed in both
  copies, `AutoEditMode` added to their `InputField` child order). The Python
  runtimes `meta-edit.py`, `form-add.py` and `form-compile.py` do not have these
  deltas yet.
- local delta of 2026-11-16, also described in the file's header:
  `tools/1c-mxl-decompile/scripts/mxl-decompile.ps1` — without `-OutputPath`
  stdout carries only the JSON; the two statistics lines are printed only
  together with `-OutputPath` (upstream prints them with `Write-Host` after the
  JSON in both modes, and under `powershell.exe -File` they reach stdout).

`tools/1c-db-ops/scripts/db-create.py` (upstream v1.10), `db-load-dt.py` (upstream v1.12),
`db-load-xml.py` (upstream v1.19) and `db-update.py` (upstream v1.13) carry a local delta,
listed under `# Local:` in each header; their `.ps1` peers are unchanged. The `ibcmd` branch
also reaches a DBMS infobase without a 1C cluster (`-Dbms` / `-DbServer` / `-DbName` /
`-DbUser` / `-DbPassword`) and takes `-IbcmdDataPath` / `-IbcmdTempPath`; `db-create` adds
`-Locale` (both engines) and `-PageSize` (`1cv8` file infobase); `db-update` adds
`-SessionTerminate` (both engines); `db-load-xml` adds `-SessionTerminate` for its `ibcmd`
`-UpdateDB` step and applies the loaded extension there (`--extension`), not the main
configuration. The shared part is `ibcmd_connection()` in `tools/_common/platform_args.py`.
`db-check.py` is not upstream code and has no `.ps1` peer: the Designer check ladder of
`content/rules/designer-batch-checks.md`.

`tools/1c-cfe-manage/scripts/cfe-diff.py` (upstream v1.0) carries a local delta in Mode A, listed
under `# Local:` in its header; `cfe-diff.ps1` is unchanged. Mode A counts own children of every kind
(a bare-name form / template / subsystem takes its ownership from its own descriptor), prints the
properties marked in `<xr:PropertyState>` with their detail and an adopted subsystem's added
`Content`, diffs each borrowed form against its `<BaseForm>`, resolves types missing from the
type map by scanning the top-level folders, lists `Language`, finds modules under `Ext/`
recursively, under `Commands/` and in the root `Ext/`, and ends with the files no line
interpreted (`[UNCLASSIFIED]`). Mode B is unchanged apart from the module search. Pinned by
`tools/tests/extension-tools-regression.py` in the ruleset source.

`tools/1c-cfe-manage/scripts/cfe-borrow.py` (canonical `cfe-borrow.ps1` v1.69) is a bounded
functional port: its functional branches are mapped to canonical ranges and covered by
`tools/tests/cfe-borrow-upstream-regression.py` (synthetic fixtures only — no PowerShell host,
no 1C platform, no network), so the attribution above applies and no platform-verified parity is
claimed. The public command line is the canon's seven business switches (`-ExtensionPath`,
`-ConfigPath`, `-Object`, `-BorrowMainAttribute`, `-Module`, `-Check`, `-Actualize`) plus the
parser's own `-h/--help`; the render-only and rebuild modes of the canon are **not** command-line
switches here — they are internal API switches of `borrow_internal(..., render_only=, rebuild=)` and
are not advertised. The module map covers the 22 metadata kinds of the canon: an unknown `-Module` name is refused, while a metadata type that has no modules simply does not acquire one. Accepted deviations,
all reported rather than hidden: the act-report text follows the canon's status semantics
(info / optional / applied) but is not byte-identical; a **newly generated** XML file is written in
the export style (UTF-8 BOM + CRLF), while an **existing** file keeps its own BOM and line endings; a
plain borrow never overwrites an existing `Module.bsl`, whereas `-Actualize` resynchronises controlled
methods in that module; conflict artifacts and backups are local hardenings; link resolution keeps the
canon's first-match policy. Write I/O is partial by design — a
borrow writes files without a rollback or crash-atomic transaction, and `-Actualize` backs up the
XML it rewrites. One inherited canon limitation is kept as is: a renamed tabular-section column is
not resolved by uuid (the canon dedupes column links by name), so a source column rename can add a
duplicate column link; adding an alias-based identity policy is a product decision that was
deliberately not taken. Linked renames keep source and extension identity, and a borrowed form is
copied as is — its `<BaseForm>` and the form are combined by the platform at runtime, never merged
here. Nested subsystems (`Subsystem.A.Subsystem.B`) are borrowed as a chain and actualized by
identity: a renamed level is renamed in the extension together with its parent registration and the
references to it, a name swap goes through a temporary name, and a duplicate link or a move between
parents is refused without touching the tree. The port validates the source descriptor of every chain
level before the first write (the canon checks the file's presence only) — the batch promise "a bad
item leaves the extension untouched" is kept, and no global transaction is introduced.

`tools/1c-db-ops/scripts/db-run.py` (upstream v1.7) adds three flags its `.ps1` peer does not have,
listed under `Deviation` in its header: `-Out` (startup errors of a batch run are written only there),
`-Wait` (wait for the client and return its exit code) and `-ClientKind thin` (the thin client —
the thick one cannot connect to a standalone server).

Not part of this skill, listed for completeness: the ruleset source also
carries a port of upstream `hooks/support-guard.mjs` for Claude Code
(`plugins/1c-rules/hooks/`, not installed with the skill), with its own copy of
this notice in `plugins/1c-rules/hooks/NOTICE.md`.

### MIT licence text

```
MIT License

Copyright (c) 2025-2026 Nick Shirokov

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `1c-uuid-check`

`tools/1c-uuid-check/scripts/uuid-check.ps1` is a port of
`check_uuid_duplicates.py` from <https://github.com/Desko77/claude-code-skills-1c>
(MIT), adapted to the Configurator XML format. The MIT terms above apply to it
under that project's own copyright.
