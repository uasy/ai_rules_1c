#!/usr/bin/env python3
"""Входящие обращения проекта: задачи GitLab, в том числе заведённые шлюзом.

Для разработчика ИС, не для отправителя. Только стандартная библиотека.
Настройки — GITLAB_URL, GITLAB_PROJECT, GITLAB_TOKEN (токен доступа
проекта) из окружения или из `.env` в текущем каталоге (или --env).

  inbox.py list [--state opened|closed|all] [--waiting]
  inbox.py show ISSUE | --report N
  inbox.py reply ISSUE | --report N --text … [--internal] [--close] [--dry-run]
  inbox.py close ISSUE | --report N [--dry-run]

ISSUE — номер задачи GitLab, --report — номер обращения шлюза. Ответ
печатается как JSON. Код выхода: 0 — успех, 1 — GitLab отказал или
недоступен, 2 — ошибка настройки или вызова.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SETTINGS = ("GITLAB_URL", "GITLAB_PROJECT", "GITLAB_TOKEN")
TIMEOUT = 30
PAGE = 100

# Шапка задачи, которую заводит шлюз, и заметки, записанной им от имени автора.
FROM = re.compile(r"\Afrom:\s*(\S+@\S+)\s*\n?", re.IGNORECASE)
REPORT = re.compile(r"^Обращение #(\d+) · источник (\S+) · версия (.+)$", re.MULTILINE)


class Failed(Exception):
    """GitLab отказал или недоступен."""


def load_env(path: str) -> dict[str, str]:
    values = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip().removeprefix("export ").strip()] = value.strip().strip("'\"")
    return values


def settings(env_path: str) -> dict[str, str]:
    file_values = load_env(env_path)
    found = {k: os.environ.get(k) or file_values.get(k, "") for k in SETTINGS}
    missing = [k for k, v in found.items() if not v]
    if missing:
        sys.exit(f"не заданы настройки: {', '.join(missing)} (окружение или {env_path})")
    return found


class GitLab:
    def __init__(self, url: str, project: str, token: str):
        self.base = url.rstrip("/") + "/api/v4"
        self.project = f"/projects/{urllib.parse.quote(project, safe='')}"
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"PRIVATE-TOKEN": self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.load(resp), resp.headers.get("x-next-page", "")
        except urllib.error.HTTPError as e:
            try:
                error = json.load(e).get("message", "")
            except ValueError:
                error = ""
            raise Failed(f"{method} {path}: {e.code} {error}".rstrip()) from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise Failed(f"GitLab недоступен: {e}") from e

    def pages(self, path: str, query: dict) -> list[dict]:
        items, page = [], "1"
        while page:
            chunk, page = self.request("GET", path, query=query | {"per_page": PAGE, "page": page})
            items.extend(chunk)
        return items

    def me(self) -> int:
        return self.request("GET", "/user")[0]["id"]

    def issues(self, state: str) -> list[dict]:
        return self.pages(f"{self.project}/issues", {"state": state, "order_by": "created_at", "sort": "desc"})

    def issue(self, iid: int) -> dict:
        return self.request("GET", f"{self.project}/issues/{iid}")[0]

    def notes(self, iid: int) -> list[dict]:
        return self.pages(f"{self.project}/issues/{iid}/notes", {"sort": "asc", "order_by": "created_at"})

    def add_note(self, iid: int, text: str, internal: bool) -> dict:
        return self.request("POST", f"{self.project}/issues/{iid}/notes", {"body": text, "internal": internal})[0]

    def close(self, iid: int) -> dict:
        return self.request("PUT", f"{self.project}/issues/{iid}", {"state_event": "close"})[0]


def report_of(issue: dict) -> dict | None:
    """Обращение шлюза по шапке задачи; задача, заведённая руками, — None."""
    description = issue.get("description") or ""
    head, m = FROM.match(description), REPORT.search(description)
    if not (head and m):
        return None
    return {"id": int(m[1]), "source": m[2], "version": m[3].strip(), "author": head[1].lower()}


def comment(note: dict, issue: dict, me: int) -> dict:
    """Заметка → комментарий. `reporter` — пишет автор обращения: через шлюз
    (строка `from:`) или сам в GitLab, если задачу заводил руками."""
    body = note["body"]
    if m := FROM.match(body):
        author, text, reporter = m[1].lower(), body[m.end():].lstrip("\n"), True
    else:
        # У задачи шлюза автор — бот шлюза: автор обращения пишет только через `from:`.
        author, text = note["author"]["name"], body
        reporter = report_of(issue) is None and note["author"]["id"] == issue["author"]["id"] != me
    return {"author": author, "created": note["created_at"], "internal": bool(note.get("internal")),
            "reporter": reporter, "text": text}


def comments(gl: GitLab, issue: dict, me: int) -> list[dict]:
    return [comment(n, issue, me) for n in gl.notes(issue["iid"]) if not n["system"]]


def waiting(issue: dict, thread: list[dict]) -> bool:
    """Ждёт ответа разработчика: открыта, и последнее слово в открытой переписке — за автором."""
    public = [c for c in thread if not c["internal"]]
    return issue["state"] == "opened" and (not public or public[-1]["reporter"])


def summary(issue: dict, thread: list[dict]) -> dict:
    report = report_of(issue)
    return {"issue": issue["iid"], "title": issue["title"], "state": issue["state"], "url": issue["web_url"],
            "created": issue["created_at"], "author": report["author"] if report else issue["author"]["username"],
            "report": report, "comments": len(thread), "waiting": waiting(issue, thread)}


def find(gl: GitLab, args) -> dict:
    if args.report is None:
        return gl.issue(args.issue)
    for issue in gl.issues("all"):
        if (r := report_of(issue)) and r["id"] == args.report:
            return issue
    raise Failed(f"нет задачи с обращением #{args.report}")


def ref_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("issue", type=int, nargs="?", help="номер задачи GitLab")
    p.add_argument("--report", type=int, help="номер обращения шлюза вместо номера задачи")


def run(gl: GitLab, args) -> object:
    if args.cmd == "list":
        me = gl.me()
        items = [summary(i, comments(gl, i, me)) for i in gl.issues(args.state)]
        return [i for i in items if i["waiting"]] if args.waiting else items

    issue = find(gl, args)
    if args.cmd == "show":
        thread = comments(gl, issue, gl.me())
        return summary(issue, thread) | {"description": issue.get("description") or "", "thread": thread}

    planned = {"issue": issue["iid"], "title": issue["title"], "state": issue["state"]}
    if args.cmd == "reply":
        planned |= {"note": args.text, "internal": args.internal}
    closing = args.cmd == "close" or args.close
    if closing:
        planned["close"] = True
    if args.dry_run:
        return {"dry_run": True} | planned
    if args.cmd == "reply":
        gl.add_note(issue["iid"], args.text, args.internal)
    if closing and issue["state"] != "closed":
        issue = gl.close(issue["iid"])
    return planned | {"state": issue["state"], "url": issue["web_url"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Входящие обращения проекта в GitLab")
    parser.add_argument("--env", default=".env", help="файл с GITLAB_* (по умолчанию ./.env)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="задачи проекта с признаком «ждёт ответа»")
    p.add_argument("--state", choices=("opened", "closed", "all"), default="opened")
    p.add_argument("--waiting", action="store_true", help="только ждущие ответа")

    ref_args(sub.add_parser("show", help="задача, шапка обращения и вся переписка"))

    p = sub.add_parser("reply", help="комментарий в задачу")
    ref_args(p)
    p.add_argument("--text", required=True)
    p.add_argument("--internal", action="store_true", help="внутренний: автору обращения не виден")
    p.add_argument("--close", action="store_true", help="закрыть после комментария")
    p.add_argument("--dry-run", action="store_true", help="показать и ничего не менять")

    p = sub.add_parser("close", help="закрыть задачу")
    ref_args(p)
    p.add_argument("--dry-run", action="store_true", help="показать и ничего не менять")

    args = parser.parse_args()
    if args.cmd != "list" and (args.issue is None) == (args.report is None):
        parser.error("нужен номер задачи или --report, одно из двух")
    if args.cmd == "reply" and args.internal and args.close:
        parser.error("причину закрытия автор должен видеть: --close без --internal")
    s = settings(args.env)
    try:
        result = run(GitLab(s["GITLAB_URL"], s["GITLAB_PROJECT"], s["GITLAB_TOKEN"]), args)
    except Failed as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
