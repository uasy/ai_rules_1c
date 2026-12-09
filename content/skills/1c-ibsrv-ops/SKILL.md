---
name: 1c-ibsrv-ops
description: "ibsrv: publish a test infobase."
---

# 1C standalone server operations

`ibsrv` is the platform's own server application: one infobase, its own HTTP endpoint, no external
web server, no root, no site files. It serves everything a publication serves — web client, thin
client over HTTP, OData, HTTP services of the configuration and of its extensions — and it is what
the debugging tools (`1c-test-debug`) and UI runs (`1c-ui-testing`) talk to.

**This is not a trivial task.** A running server holds its database exclusively, keeps a stale lock
file after every stop and can take minutes to disappear. Drive it through the scripts below, not by
hand, and read [docs/troubleshooting.md](docs/troubleshooting.md) when a client does not arrive
where it should.

## Two decisions, and which setting carries each

| Decision | Options | Where it is recorded |
|---|---|---|
| how the infobase is **worked with** | file (`/F`) or server (`/S`, `/WS`) | `INFOBASE_KIND` |
| if server — **who serves it** | this standalone server (has to be started) or a 1C cluster (already running, nothing to start) | `IBSRV_DIR`: the infobase directory a server is raised over; empty = nothing to start |

The addresses and the storage are separate again:

| What | File infobase | Standalone server | Cluster |
|---|---|---|---|
| where a client connects | `/F <INFOBASE_PATH>` | `/S <host>:<gate port>\<name>` or `/WS <INFOBASE_PUBLISH_URL>` | `/S <host>\<ref>` or `/WS …` |
| what `INFOBASE_PATH` holds | the directory of the base | the connection string (`localhost:1541\<name>`) | the connection string |
| where the data lies | that directory | `IBSRV_DIR` — the database, with the server's `server.yml` and `data` next to it | the DBMS |

A settings set that contradicts itself is the most common cause of a lost hour: `INFOBASE_KIND=file`
with a server running over the same directory means every `/F` fails, and a publication URL of a
server nobody started means every check reports «сервер не отвечает».

## Tools

| Script | What it does |
|---|---|
| `scripts/ibsrv.py status` | the state: publication, connection, pid, sessions by application, locks |
| `scripts/ibsrv.py start \| restart \| stop` | lifecycle: waits out a slow stop, falls back to `kill -9`, removes the stale `lock.pid` |
| `scripts/ib-sessions.py <pid \| auto> list \| terminate-all [<app-id>]` | sessions of the server: leftovers of killed clients hold licenses until terminated |
| `scripts/ibcmd-run.py [--timeout <s>] [--offline] <ibcmd arguments>` | any `ibcmd` command against this project's server: finds its pid, answers the credential prompts, kills a run that hangs |

Creating the base and the server configuration, the publication block for extension services and
several instances on one machine — [docs/setup.md](docs/setup.md).

## Lifecycle and the shell that starts it

`start` spawns the server with `setsid` and waits for `ready` in `ibsrv.log`; `status` finds the
process by name and by the exact `--data=<IBSRV_DIR>/data` argument, so one infobase directory that
is a prefix of another is not mistaken for it. Both work inside the process namespace of the shell
that ran them.

When DSH runs Bash under its local `bwrap` sandbox (`dsh-sandbox-local`), each call gets its own
private PID namespace (`--unshare-pid --die-with-parent`), so a server started by one call ends with
that call: the next call reports
`NOT RUNNING`, the ports are free and `start` succeeds again. `setsid` does not change that, and
neither does the platform's `--daemon`: the daemon stays in the same namespace, and it closes stdio,
so `ibsrv.py` would read an empty log and never see `ready` (`-d` is `--data`, not the daemon).
Outside the sandbox — an ordinary host shell — the server persists between calls.

**Run the whole cycle in one call** — `ibsrv.py start`, the client work, `ibsrv.py stop` in the same
command. The server is then up for the clients, and the orderly stop (database shutdown, removal of
the stale `lock.pid`) runs while its owner still exists.

**A server that must outlive the call** — a debug or UI sequence spread over several calls — is a
managed background job: a command that starts the server and stays in the foreground itself (a
waiter or a wrapper), never a `start` that returns and leaves nothing running. The job belongs to
the session that started it: it appears in `job_list` and is stopped by `job_kill` only there, and
the session's own teardown ends it. `job_kill` terminates the namespace's processes without an
orderly `ibsrv` shutdown, so it can leave `lock.pid` and a half-applied update behind — prefer
`ibsrv.py stop` inside the owning call or in its trap, and keep `job_kill` as the fallback. A later
call cannot stop the server either: a private namespace hides it, so `pgrep` and `ibsrv.py status`
report `NOT RUNNING` and `stop` has no pid to work with. Do not rely on `nohup`/`setsid` to keep a
server alive: they cannot escape this namespace. Outside it — a host shell — a detached server does
survive, and then it is untracked: no bookkeeping owns it and it holds the ports and the database
lock until someone stops it there.

A private namespace sees only its own processes — a sibling call and the host are invisible from
inside it, while the host sees this call's processes. Ports busy while `status` reports `NOT RUNNING`
therefore mean the server lives elsewhere — another session, the host. Report it to the operator: do
not start a second server around it and do not kill a pid guessed from a port.

## Order of work

1. **Before anything that uses the infobase** — `ibsrv.py status`. A server that is not running is
   reported to the operator, not started behind their back on a machine that is not yours.
2. **Before a run with clients** — `ib-sessions.py auto list`: leftovers can hold the licenses
   needed by the next client. Existing sessions are not automatically test leftovers. Terminate
   identified leftovers only with operator authorization; `terminate-all` requires authorization
   covering every session in this infobase. The UI runner cleans up sessions created during its run.
3. **After loading a configuration or an extension** — `ibsrv.py restart`: sessions cache metadata,
   and then the data update, which `config apply` does not do ([docs/setup.md](docs/setup.md)).
4. **Before Designer, `ibcmd` offline or a `/F` client** — `ibsrv.py stop`: the server holds the
   database exclusively.

Loading a configuration or an extension into a running server goes **through** it:
`ibcmd-run.py infobase config import|apply …` — with `--dynamic=disable
--session-terminate=force`, so the update takes the exclusive lock instead of degrading to a
dynamic one. The same wrapper works offline (`--offline`), with the server stopped. An update that hangs
or breaks off has its own order of recovery — [docs/setup.md](docs/setup.md).

## Related

- `1c-test-debug` — executing BSL and reading the event log through the debug extension published
  by this server; diagnosing a run that produced nothing.
- `1c-ui-testing` — the test client runs in the infobase this server publishes; the test manager
  works in a file base of its own and needs no server at all.
- `1c-metadata-manage` — creating infobases and loading configurations with Designer / `ibcmd`
  (`db-ops`), for everything that is not about the running server.
