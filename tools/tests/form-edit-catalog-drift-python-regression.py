#!/usr/bin/env python3
"""Static drift check: the generated event catalog against the canonical `form-edit.ps1`.

The catalog is reference data copied once from `Get-FormEventCatalog`, so the only thing that
can rot is a newer `.ps1`: this test re-reads the frozen PowerShell source with its own small
parser (no PowerShell host, no runtime dependency) and compares it with
`_form_events_catalog.EVENT_CATALOG` exactly — type keys, event keys, their order, every row
field and the nested version-dependent parameter lists.

Run: python3 tools/tests/form-edit-catalog-drift-python-regression.py
"""

import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "content/skills/1c-metadata-manage/tools/1c-form-edit/scripts"
PS1 = SCRIPTS / "form-edit.ps1"
sys.path.insert(0, str(SCRIPTS))

import _form_events_catalog  # noqa: E402


def _split_args(text):
    """Split a PowerShell @(...) argument list on top-level commas."""
    args, depth, current, in_string = [], 0, "", False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            current += char
            if char == '"':
                if index + 1 < len(text) and text[index + 1] == '"':
                    current += '"'
                    index += 2
                    continue
                in_string = False
        elif char == '"':
            in_string = True
            current += char
        elif char == "(":
            depth += 1
            current += char
        elif char == ")":
            depth -= 1
            current += char
        elif char == "," and depth == 0:
            args.append(current.strip())
            current = ""
        else:
            current += char
        index += 1
    if current.strip():
        args.append(current.strip())
    return args


def _value(arg):
    arg = arg.strip()
    if arg.startswith("@("):
        return [_value(item) for item in _split_args(arg[2:-1])]
    if arg.startswith('"'):
        return arg[1:-1].replace('""', '"')
    if re.fullmatch(r"-?\d+", arg):
        return int(arg)
    return arg


def read_canonical_catalog(path=PS1):
    """Parse `function Get-FormEventCatalog { return @{ … } }` into (types, rows)."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("function Get-FormEventCatalog"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    catalog, current = {}, None
    for raw in lines[start + 1:end]:
        line = raw.strip()
        type_match = re.match(r'^"([A-Za-z]+)" = @\{$', line)
        if type_match:
            current = type_match.group(1)
            catalog[current] = {}
            continue
        row = re.match(r'^"([^"]+)" = @\((.*)\)$', line)
        if row and current:
            catalog[current][row.group(1)] = [_value(arg) for arg in _split_args(row.group(2))]
    return catalog


class CatalogDriftTest(unittest.TestCase):
    def test_generated_catalog_matches_the_canonical_ps1(self):
        canonical = read_canonical_catalog()
        generated = _form_events_catalog.EVENT_CATALOG
        self.assertEqual(sorted(canonical), sorted(generated),
                         "the set of element types differs from form-edit.ps1")
        for element in canonical:
            self.assertEqual(list(canonical[element].keys()),
                             list(generated[element].keys()),
                             f"event names/order for {element} differ from form-edit.ps1")
            for event, row in canonical[element].items():
                self.assertEqual(row, list(generated[element][event]),
                                 f"{element}.{event} differs from form-edit.ps1")
                self.assertEqual(6, len(row), f"{element}.{event} must keep the 6-field layout")

    def test_catalog_size_is_the_canonical_one(self):
        canonical = read_canonical_catalog()
        self.assertEqual(27, len(canonical))
        self.assertEqual(205, sum(len(events) for events in canonical.values()))

    def test_version_dependent_parameters_are_lists(self):
        nested = [(element, event) for element, events in read_canonical_catalog().items()
                  for event, row in events.items() if isinstance(row[2], list)]
        self.assertEqual(4, len(nested), nested)
        for element, event in nested:
            self.assertIsInstance(_form_events_catalog.EVENT_CATALOG[element][event][2], list)

    def test_lookup_uses_the_canonical_case(self):
        entry = _form_events_catalog.event_entry("InputField", "OnChange")
        self.assertEqual("ПриИзменении", entry[0])
        self.assertIsNone(_form_events_catalog.event_entry("InputField", "onchange"))
        self.assertIsNone(_form_events_catalog.event_entry("NoSuchType", "OnChange"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
