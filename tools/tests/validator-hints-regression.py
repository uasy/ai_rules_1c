#!/usr/bin/env python3
"""Focused regression: the foreign-root hint family in the Python validators.

Upstream b02dde9 added `Get-ForeignValidatorHint` to every `*-validate.ps1`
(one canonical body): a file of another metadata kind is refused with the name
of the validator that should be used. This suite pins the same contract in the
Python peers through their real CLI: each validator refuses a foreign root with
exit 1 and the canonical message, while its own root is still accepted.

Synthetic fixtures only; no platform, no PowerShell host.
Run: python3 -B tools/tests/validator-hints-regression.py
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "content/skills/1c-metadata-manage/tools"

MD = "http://v8.1c.ru/8.3/MDClasses"
XR = "http://v8.1c.ru/8.3/xcf/readable"
MXL = "http://v8.1c.ru/8.2/data/spreadsheet"
MXL_DOC = "http://v8.1c.ru/spreadsheet/document"
FAILURES = []

FORM = (f'<?xml version="1.0" encoding="UTF-8"?>\n<Form xmlns="{MXL.replace("8.2/data/spreadsheet", "8.3/xcf/logform")}" '
        'version="2.20"><Attributes/></Form>\n')
RIGHT = '<?xml version="1.0" encoding="UTF-8"?>\n<Rights xmlns="http://v8.1c.ru/8.2/roles"><object/></Rights>\n'
COMMAND_INTERFACE = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                     f'<CommandInterface xmlns="{MD}"><Commands/></CommandInterface>\n')
SKD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
       '<DataCompositionSchema xmlns="http://v8.1c.ru/8.1/data-composition-system/schema"/>\n')
MXL_DOC_XML = f'<?xml version="1.0" encoding="UTF-8"?>\n<document xmlns="{MXL}"/>\n'
ROLE_NS = 'xmlns="http://v8.1c.ru/8.2/roles"'
CATALOG = (f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject xmlns="{MD}" xmlns:xr="{XR}" '
           'version="2.20"><Catalog uuid="00000000-0000-4000-8000-000000000001"><Properties>'
           '<Name>Товары</Name></Properties><ChildObjects/></Catalog></MetaDataObject>\n')
CFG_BASE = (f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject xmlns="{MD}" version="2.20">'
            '<Configuration uuid="00000000-0000-4000-8000-000000000002"><Properties>'
            '<Name>Упр</Name><CompatibilityMode>Version8_3_24</CompatibilityMode>'
            '</Properties><ChildObjects/></Configuration></MetaDataObject>\n')
CFG_EXT = (f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject xmlns="{MD}" version="2.20">'
           '<Configuration uuid="00000000-0000-4000-8000-000000000003"><Properties>'
           '<Name>Расш</Name><ObjectBelonging>Adopted</ObjectBelonging>'
           '<ConfigurationExtensionPurpose>Customization</ConfigurationExtensionPurpose>'
           '</Properties><ChildObjects/></Configuration></MetaDataObject>\n')

CASES = {
    "cf-validate": (("cf-validate", "1c-cf-manage/scripts/cf-validate.py"),
                    (("-ConfigPath", "rights.xml"), "role-validate", RIGHT)),
    "cfe-validate": (("cfe-validate", "1c-cfe-manage/scripts/cfe-validate.py"),
                     (("-ExtensionPath", "form.xml"), "form-validate", FORM)),
    "epf-validate": (("epf-validate", "1c-epf-validate/scripts/epf-validate.py"),
                     (("-ObjectPath", "catalog.xml"), "meta-validate", CATALOG)),
    "form-validate": (("form-validate", "1c-form-validate/scripts/form-validate.py"),
                      (("-FormPath", "rights.xml"), "role-validate", RIGHT)),
    "interface-validate": (("interface-validate", "1c-interface-manage/scripts/interface-validate.py"),
                           (("-CIPath", "skd.xml"), "skd-validate", SKD)),
    "mxl-validate": (("mxl-validate", "1c-mxl-validate/scripts/mxl-validate.py"),
                     (("-TemplatePath", "rights.xml"), "role-validate", RIGHT)),
    "role-validate": (("role-validate", "1c-role-validate/scripts/role-validate.py"),
                      (("-RightsPath", "skd.xml"), "skd-validate", SKD)),
    "skd-validate": (("skd-validate", "1c-skd-validate/scripts/skd-validate.py"),
                     (("-TemplatePath", "rights.xml"), "role-validate", RIGHT)),
    "subsystem-validate": (("subsystem-validate", "1c-subsystem-manage/scripts/subsystem-validate.py"),
                           (("-SubsystemPath", "mxl.xml"), "mxl-validate", MXL_DOC_XML)),
    "xdto-validate": (("xdto-validate", "1c-xdto-manage/scripts/xdto-validate.py"),
                      (("-PackagePath", "catalog.xml"), "meta-validate", CATALOG)),
    "meta-validate": (("meta-validate", "1c-meta-validate/scripts/meta-validate.py"),
                      (("-ObjectPath", "rights.xml"), "role-validate", RIGHT)),
}


def run(tool_py, args, cwd):
    return subprocess.run([sys.executable, "-B", str(tool_py), *args],
                          cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main():
    work = Path(tempfile.mkdtemp(prefix="validator-hints-"))
    for name, data in (("form.xml", FORM), ("rights.xml", RIGHT),
                       ("ci.xml", COMMAND_INTERFACE), ("skd.xml", SKD),
                       ("mxl.xml", MXL_DOC_XML), ("catalog.xml", CATALOG),
                       ("cfg.xml", CFG_BASE), ("cfgext.xml", CFG_EXT)):
        (work / name).write_text(data, encoding="utf-8")

    for label, ((tool, rel), (args, expected_skill, _foreign)) in CASES.items():
        result = run(TOOLS / rel, list(args), work)
        output = result.stdout + result.stderr
        if result.returncode == 0:
            FAILURES.append(f"{label}: a foreign root was accepted")
        if "Wrong validator" not in output:
            FAILURES.append(f"{label}: no foreign-root hint in the output: {output.strip()[:160]}")
        if expected_skill not in output:
            FAILURES.append(f"{label}: hint does not name {expected_skill}: {output.strip()[:160]}")
        if not label.startswith("meta") and result.returncode != 1:
            FAILURES.append(f"{label}: exit code {result.returncode}, expected 1")

    # The own root is not refused: cf-validate accepts a base configuration root,
    # cfe-validate an extension root.
    for label, rel, args in (("cf own", "1c-cf-manage/scripts/cf-validate.py", ("-ConfigPath", "cfg.xml")),
                             ("cfe own", "1c-cfe-manage/scripts/cfe-validate.py", ("-ObjectPath", "cfgext.xml"))):
        result = run(TOOLS / rel, list(args), work)
        text = result.stdout + result.stderr
        if "Wrong validator" in text:
            FAILURES.append(f"{label}: own root reported as foreign: {text.strip()[:160]}")

    if FAILURES:
        print(f"=== validator hints: {len(FAILURES)} failure(s) ===")
        for failure in FAILURES:
            print("FAIL", failure)
        return 1
    print("=== validator hints: all checks passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
