---
name: 1c-test-debug
description: "Test infobase: BSL, event log, HTTP, /CheckModules."
---

# 1C test and debug tools

Facts about a running test infobase, obtained without a person at the screen: execute code in it,
read its event log, call its HTTP services, check that its modules compile. UI scenarios themselves
are the `1c-ui-testing` skill; this skill is what they, and every other verification, lean on.

**This is not a trivial task.** The tools act on a real infobase through its publication and
Designer. Before relying on them: read this file to the end, check that `.dev.env` has the keys
below, and run `scripts/check-services.py` once — an unpublished service is found in a second, not
halfway through a task.

## What is needed

| Need | Where it comes from |
|---|---|
| `PLATFORM_PATH`, `INFOBASE_KIND`, `IB_USER`, `IB_PASSWORD` | `.dev.env` of the project |
| `INFOBASE_PATH` — the **client's** target: a directory for a file base, a connection string (`localhost:1541\<name>`) for a served one | `.dev.env`; the two layers — skill `1c-ibsrv-ops` |
| `INFOBASE_PUBLISH_URL` — `http://localhost:<port>/<base>` | `.dev.env`; the publication itself and its lifecycle — skill `1c-ibsrv-ops`, or `web-ops` of `1c-metadata-manage` for a web-server publication |
| the debug extension (`Dbg_Executor`, `Dbg_LogReader`) loaded into the infobase | built from the template in `extension/` by `scripts/build-debug-extension.py`, never kept in the project — [docs/debug-extension.md](docs/debug-extension.md) |
| a user with full rights in `IB_USER` | the extension has no role of its own |

The scripts find the project root as the nearest directory above the working directory that holds
`.dev.env`: run them from inside the project.

**No debug extension in the infobase** — both services 404 while the publication names them — is
offered, not fixed: tell the user, and run `build-debug-extension.py --load` only after they agree
and only against a test infobase. `Dbg_Executor` runs any code it receives
([docs/debug-extension.md](docs/debug-extension.md), «Installing into a target infobase»).

## Tools

| Script | What it does |
|---|---|
| `scripts/ib-http.py <METHOD> <path> [--data <json> \| --data-file <file>] [--no-auth] [--user <name> --password-file <file>] [--include]` | any HTTP call to the publication with credentials from `.dev.env`; `--no-auth` checks a refusal; `--user` calls as another infobase user, the password taken from the first line of the file (checks the rights of a role — in a БСП configuration the user must be an element of `Справочник.Пользователи`, otherwise the session start refuses it whatever its roles); `--include` prints the response headers |
| `scripts/ib-http.py --exec <file.bsl>`, `--code "<BSL>"` | runs BSL through `Dbg_Executor`, prints `Результат`; exit 3 — the server closed the connection without an answer (its module crashed on the code: read the infobase event log and the server's own output, do not resend the same code blindly) |
| `scripts/ib-errors.py [<since>] [<count>] [--all]` | error events of the event log: runtime errors (`_$PerformError$_`) first, background job noise hidden |
| `scripts/check-modules.py [<filter>]` | Designer `/CheckModules` for thin client, web client and server on the **loaded** configuration |
| `scripts/check-services.py` | the environment without secrets (publication, infobase kind and path, platform, user), then both debug services published and answering; names the reason when not |
| `scripts/build-debug-extension.py [--load]` | builds the debug extension for this configuration into `tmp/АгентОтладкаHTTP`; `--load` puts it into the test infobase through the standalone server |

**Use `ib-http.py`, not `curl`.** With `curl -u user:password` the password lands on the command
line and in every log of the session; the script takes it from `.dev.env`.

## `Dbg_Executor` and Gate 3a

Two kinds of check go through `Dbg_Executor`, and only the first is Gate 3a (`content/rules/verification-gates.md`):

- **Read-only** — reads data and computes a value; no `Записать`, `Удалить`, `НачатьТранзакцию`, register movements. It stands in for Gate 3a only when `TOOL_DATA` is `auto` and `1c-data-mcp` is not available in the session; state the expected result before the run and report it as `Gate 3a (Dbg_Executor)`. With `1c-data-mcp` available, Gate 3a goes through it.
- **With a rolled-back transaction** (below) — creates the state it needs. Gate 3a forbids that, so it is reported as a server-side check of this skill, not as Gate 3a. A check worth repeating is saved as a `unit` test of `1c-ui-testing` — the project runner `content/skills/1c-business-tests/SKILL.md` reuses.

No debug extension in the infobase — Gate 3a is not run (`Gate 3a not run — debug extension not loaded`); installing it is offered as above.

**Never in parallel with a UI driver.** Do not run `Dbg_Executor` while a UI driver works the same infobase — QA MCP, the `1c-ui-testing` runner or a browser. UI-driving sessions are serialized per infobase and target client/port, and this skill adds no exception. Gate 3a scope is unchanged: the fallback stays read-only and only under `TOOL_DATA=auto` without `1c-data-mcp`.

## Server-side checks

A rule whose outcome depends on data or schema state the infobase does not have is checked inside
a transaction that is always rolled back:

```bsl
НачатьТранзакцию();
Попытка
	// create the state: schema rows, duplicates, special value types
	Результат = <проверяемая функция>(...);  // reads the state in the same transaction
Исключение
	Результат = ОписаниеОшибки();
КонецПопытки;
Если ТранзакцияАктивна() Тогда
	ОтменитьТранзакцию();
КонецЕсли;
```

Never "set it and put it back": a failure in the middle leaves the infobase changed. Fingerprints
before and after (`ВерсияДанных` of the touched objects, record counts) prove nothing was left.

The same ownership rule holds for a check that runs outside a transaction, but it is **not** Gate 3a:
Gate 3a itself stays read-only. A writable check needs an explicit authorization and may mutate only
its own synthetic fixture — an isolated, owned one that the project already has, reused rather than
recreated; it never creates configuration role metadata or a new user just to run a check. It removes
what the run created, restores what it reused (it never deletes an existing role or fixture), and
proves both. Without such a fixture the check is reported as `BLOCKED-UNVERIFIED`, not replaced by a
weaker observation.

**Full rights are not user proof.** `Dbg_Executor` runs as a user with full rights, so a passing
server-side check says nothing about what an ordinary user sees or is allowed to do — a right, a
role or a restriction needs a run as that user, and a user-visible behaviour needs UI confirmation
(Gate 3a is not UI evidence). Never drive UI and debug calls against the same infobase at the same
time: the mutation in the middle of a UI run is the failure mode described in
[`1c-ui-testing`](../1c-ui-testing/SKILL.md) «Preconditions».

Pitfalls of code sent to `Dbg_Executor`:

- Global-context manager names (`Отчеты`, `Справочники`, …) cannot be assigned; `Новый` is a keyword.
- Query aliases cannot be reserved words (`В`, `По`, `Неопределено`).
- A `Соответствие` whose keys are not identifiers breaks the JSON answer — return arrays of
  structures.
- A characteristic type created in a check must have a value type that is a subset of the chart's
  type **with its qualifiers**: `Новый ОписаниеТипов("Число", Метаданные.ПланыВидовХарактеристик.<Имя>.Тип.КвалификаторыЧисла)`;
  a bare `Новый ОписаниеТипов("Число")` fails with «Тип не является подмножеством типа значений
  плана видов характеристик».
- A session from `ПолучитьСеансыИнформационнойБазы()` has `НачалоСеанса`, `ИмяПриложения`,
  `НомерСеанса`, `Пользователь`, `ИмяКомпьютера` — not `ДатаНачала`.
- Reading an attribute through a reference is served from the session cache; after writes made by
  another session read by query.
- A configuration may contain БСП only partially: confirm a library function exists in the sources
  before calling it — neither the linter nor `Выполнить()` checks that in advance.

## Diagnosing a run that produced nothing

In this order, and before repeating anything:

1. **The runner's own output** — `1c-ui-testing` runners stop a hung run and name why.
2. **`ib-errors.py <minutes>`** — a module that does not compile, an unhandled error before a
   scenario started, a failed server call: all are `_$PerformError$_` with text and line.
3. **Sessions** — `ib-http.py --exec` with `ПолучитьСеансыИнформационнойБазы()`: a leftover web
   client or test client session blocks a file infobase.
4. **`check-modules.py <object>`** after loading changed modules — undefined methods and methods
   unavailable in a client, which neither the linter nor the load reports.
5. **[docs/troubleshooting.md](docs/troubleshooting.md)** — an extension that loads and does
   nothing, a security prompt nobody can answer, a request that dies without an answer. Symptoms of
   the server that publishes the base — `1c-ibsrv-ops/docs/troubleshooting.md`.

An environment the tools cannot fix — the server not running, the screen locked, the infobase held
by a foreign process — is reported to the operator, not worked around.

A debug sequence spans several calls — the server is started, code runs, the log is read — and the
server has to be alive for all of them. When DSH runs Bash under its local `bwrap` sandbox, each
call gets its own private PID namespace, so a server started by one call ends with it: keep it as a
managed background job whose
command stays in the foreground and stops the server from that call or its trap, or have it started
on the host, outside the sandbox. `job_kill` on its own ends the processes without an orderly
`ibsrv` shutdown, so it is the fallback, not the plan —
[../1c-ibsrv-ops/SKILL.md](../1c-ibsrv-ops/SKILL.md), «Lifecycle and the shell that starts it».

## Related

- `1c-ui-testing` — UI scenarios; its runner uses `ib-errors.py` of this skill for diagnostics.
- `1c-ibsrv-ops` — the standalone server that publishes this infobase: setup, lifecycle, sessions.
- `1c-metadata-manage` — loading configuration and extensions (`db-ops`), publishing through a web
  server (`web-ops`), creating the debug extension (`cfe-manage`, `meta-compile`).
