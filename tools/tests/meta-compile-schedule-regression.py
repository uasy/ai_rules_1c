#!/usr/bin/env python3
"""Focused regression for the meta-compile v1.132/v1.133 port (schedule + modules).

Canonical contracts (upstream v1.132/v1.133):
  * `modules: false` writes no empty ObjectModule / ManagerModule /
    ValueManagerModule / RecordSetModule stubs; the flag is read BEFORE the first
    write and keeps the canon's forgiving boolean reader;
  * `schedule` (ScheduledJob only) is parsed and validated before any write and
    produces Ext/Schedule.xml with the canon's attribute order, sorted unique
    weekDays/months, the file's BOM/CRLF and no final newline;
  * a bad key, time, date, integer or a schedule on another type is
    `[ERROR] schedule: …` (or the type message) on stderr, exit 1, no files.

Run: python3 -B tools/tests/meta-compile-schedule-regression.py
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "content", "skills", "1c-metadata-manage", "tools",
                    "1c-meta-compile", "scripts", "meta-compile.py")
FAILURES = []

CONFIG = ('<?xml version="1.0" encoding="UTF-8"?>\n'
          '<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="2.20">'
          '<Configuration uuid="11111111-1111-1111-1111-111111111111">'
          "<Properties><Name>База</Name></Properties><ChildObjects/></Configuration>"
          "</MetaDataObject>\n")


def compile_defn(definition, label):
    """Run the compiler on `definition`; return (rc, stdout, stderr, src dir)."""
    work = tempfile.mkdtemp(prefix="mc-sched-")
    out = os.path.join(work, "src")
    os.makedirs(out)
    with open(os.path.join(out, "Configuration.xml"), "w", encoding="utf-8") as fh:
        fh.write(CONFIG)
    json_path = os.path.join(work, "def.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(definition, fh, ensure_ascii=False)
    proc = subprocess.run([sys.executable, "-B", TOOL, "-JsonPath", json_path,
                           "-OutputDir", out], capture_output=True, text=True,
                          encoding="utf-8", cwd=work)
    return proc.returncode, proc.stdout, proc.stderr, out


def files_under(root):
    result = []
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            result.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
    return sorted(result)


def test_schedule_valid(work):
    definition = {"type": "ScheduledJob", "name": "Задание", "methodName": "Метод",
                  "schedule": {"beginTime": "8:15", "weekDays": [5, 1, 3, 1],
                               "months": [12, 1], "repeatPause": "60"}}
    rc, out, err, src = compile_defn(definition, "valid")
    if rc != 0:
        FAILURES.append(f"schedule valid: rc={rc} stderr={err.strip()[:200]}")
        return
    path = os.path.join(src, "ScheduledJobs", "Задание", "Ext", "Schedule.xml")
    if not os.path.isfile(path):
        FAILURES.append("schedule valid: Ext/Schedule.xml was not written")
        return
    raw = open(path, "rb").read()
    if not raw.startswith(b"\xef\xbb\xbf"):
        FAILURES.append("schedule valid: no UTF-8 BOM")
    if raw.endswith(b"\n"):
        FAILURES.append("schedule valid: a final newline was written")
    if b"\n" in raw.replace(b"\r\n", b""):
        FAILURES.append("schedule valid: not pure CRLF")
    text = raw.decode("utf-8-sig")
    attributes = ('BeginDate="0001-01-01" EndDate="0001-01-01" BeginTime="08:15:00" '
                  'EndTime="00:00:00" CompletionTime="00:00:00" CompletionInterval="0" '
                  'RepeatPeriodInDay="0" RepeatPause="60" WeekDayInMonth="0" DayInMonth="0" '
                  'WeeksPeriod="1" DaysRepeatPeriod="1"')
    if attributes not in text:
        FAILURES.append(f"schedule valid: attributes differ: {text.split(chr(10))[2][:200]}")
    for expected in ('<ent:WeekDays>1 3 5</ent:WeekDays>',
                     '<ent:Months>1 12</ent:Months>',
                     'version="2.20"', 'xmlns:ent="http://v8.1c.ru/8.1/data/enterprise"'):
        if expected not in text:
            FAILURES.append(f"schedule valid: missing {expected}")
    for rel in ("ScheduledJobs/Задание.xml", "ScheduledJobs/Задание/Ext/Schedule.xml"):
        if rel not in files_under(src):
            FAILURES.append(f"schedule valid: {rel} missing")


def test_schedule_defaults(work):
    rc, _out, err, src = compile_defn(
        {"type": "ScheduledJob", "name": "Деф", "methodName": "Метод", "schedule": {}}, "defaults")
    if rc != 0:
        FAILURES.append(f"schedule defaults: rc={rc} stderr={err.strip()[:200]}")
        return
    path = os.path.join(src, "ScheduledJobs", "Деф", "Ext", "Schedule.xml")
    if not os.path.isfile(path):
        FAILURES.append("schedule defaults: Ext/Schedule.xml was not written")
        return
    text = open(path, encoding="utf-8-sig").read()
    if "1 2 3 4 5 6 7" not in text:
        FAILURES.append("schedule defaults: weekDays default is not 1..7")
    if "1 2 3 4 5 6 7 8 9 10 11 12" not in text:
        FAILURES.append("schedule defaults: months default is not 1..12")


def test_schedule_refusals(work):
    cases = (
        ("unknown key", {"nope": 1}, "unknown key 'nope'"),
        ("bad time", {"beginTime": "24:00"}, 'beginTime = "24:00"'),
        ("bad date", {"beginDate": "2024-02-31"}, 'beginDate = "2024-02-31"'),
        ("int range", {"dayInMonth": 32}, "dayInMonth = 32"),
        ("non-int", {"weekDays": ["a"]}, 'weekDays contains "a"'),
        # The canon matches the raw value: surrounding whitespace must be refused.
        ("scalar spaces", {"repeatPause": " 1 "}, "repeatPause =  1 : expected an integer"),
        ("weekday spaces", {"weekDays": [" 1 "]}, 'weekDays contains " 1 "'),
        ("not object", "x", "expected an object"),
    )
    for label, schedule, needle in cases:
        rc, _out, err, src = compile_defn(
            {"type": "ScheduledJob", "name": "Отказ", "methodName": "Метод",
             "schedule": schedule}, label)
        if rc != 1:
            FAILURES.append(f"schedule {label}: expected exit 1, got {rc}")
        if "[ERROR] schedule:" not in err or needle not in err:
            FAILURES.append(f"schedule {label}: stderr lacks {needle!r}: {err.strip()[:160]}")
        created = [f for f in files_under(src) if f != "Configuration.xml"]
        if created:
            FAILURES.append(f"schedule {label}: files were created before the refusal: {created}")

    rc, _out, err, src = compile_defn(
        {"type": "Catalog", "name": "Спр", "schedule": {"beginTime": "08:00"}}, "wrong type")
    if rc != 1 or "schedule is only valid for type ScheduledJob (got Catalog)" not in err:
        FAILURES.append(f"schedule wrong type: rc={rc} stderr={err.strip()[:160]}")


def test_modules_flag(work):
    rc, _out, err, src = compile_defn(
        {"type": "Report", "name": "Отчёт", "modules": False}, "modules false")
    if rc != 0:
        FAILURES.append(f"modules false: rc={rc} stderr={err.strip()[:160]}")
    elif [f for f in files_under(src) if f.endswith(".bsl")]:
        FAILURES.append(f"modules false: stubs created: {files_under(src)}")

    rc, _out, err, src = compile_defn({"type": "Report", "name": "Отчёт2"}, "modules default")
    if rc != 0:
        FAILURES.append(f"modules default: rc={rc} stderr={err.strip()[:160]}")
    else:
        names = sorted(os.path.basename(f) for f in files_under(src) if f.endswith(".bsl"))
        if names != ["ManagerModule.bsl", "ObjectModule.bsl"]:
            FAILURES.append(f"modules default: unexpected stubs {names}")

    rc, _out, err, src = compile_defn(
        {"type": "Report", "name": "Отчёт3", "modules": "false"}, "modules string false")
    if rc != 0 or [f for f in files_under(src) if f.endswith(".bsl")]:
        FAILURES.append("modules string false: the canon's forgiving reader was not honoured")


def main():
    work = tempfile.mkdtemp(prefix="mc-sched-main-")
    try:
        test_schedule_valid(work)
        test_schedule_defaults(work)
        test_schedule_refusals(work)
        test_modules_flag(work)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    if FAILURES:
        for failure in FAILURES:
            print(f"FAIL {failure}")
        print(f"=== {len(FAILURES)} failure(s) ===")
        return 1
    print("=== meta-compile schedule/modules regression: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
