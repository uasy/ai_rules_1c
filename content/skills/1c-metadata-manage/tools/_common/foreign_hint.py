# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Not upstream code: a local Python helper (see NOTICE.md, "Hardened metadata
# Python entry points").
"""foreign_hint — "foreign root, wrong validator" (the foreign_validator_hint family).

Canonical PS reference: upstream b02dde9, where the same body is duplicated in every
`*-validate.ps1` and in the upstream `meta-validate.py`. The helper reads only the file
root; the check pages stay with the validator itself. Returns None when the root is not
recognised or is ambiguous (a Configuration with neither marker set, or with both).
"""

import os
import sys

from lxml import etree

MD_NS = "http://v8.1c.ru/8.3/MDClasses"
MXL_NS = "http://v8.1c.ru/8.2/data/spreadsheet"
MXL_DOC_NS = "http://v8.1c.ru/spreadsheet/document"

TYPE_HINTS = {
    "externaldataprocessor": ("an external data processor", "epf-validate"),
    "externalreport": ("an external report", "erf-validate"),
    "subsystem": ("a subsystem", "subsystem-validate"),
    "xdtopackage": ("an XDTO package", "xdto-validate"),
}
ROOT_HINTS = {
    "form": ("a managed form", "form-validate"),
    "rights": ("a role", "role-validate"),
    "commandinterface": ("a command interface", "interface-validate"),
    "datacompositionschema": ("a data composition schema", "skd-validate"),
}


def _qname(tag):
    q = etree.QName(tag)
    return q.localname, (q.namespace or "")


def foreign_validator_hint(root, path=None):
    """The validator hint for a foreign root, or None."""
    if root is None or not isinstance(root.tag, str):
        return None
    root_name, root_ns = _qname(root.tag)
    family = None
    skill = None
    if root_name.lower() == "metadataobject" and root_ns == MD_NS:
        type_nodes = []
        for child in root:
            if isinstance(child.tag, str) and _qname(child.tag)[1] == MD_NS:
                type_nodes.append(child)
        if len(type_nodes) != 1:
            return None
        tn = _qname(type_nodes[0].tag)[0].lower()
        if tn == "configuration":
            props = None
            for child in type_nodes[0]:
                if (isinstance(child.tag, str) and _qname(child.tag)[0] == "Properties"
                        and _qname(child.tag)[1] == MD_NS):
                    props = child
                    break
            has_ext = has_base = False
            if props is not None:
                for prop in props:
                    if not isinstance(prop.tag, str):
                        continue
                    ln = _qname(prop.tag)[0]
                    if ln in ("ObjectBelonging", "ConfigurationExtensionPurpose"):
                        has_ext = True
                    if ln in ("CompatibilityMode", "DataLockControlMode",
                              "ObjectAutonumerationMode"):
                        has_base = True
            if has_ext and not has_base:
                return _result("a configuration extension root", "cfe-validate", path)
            if has_base and not has_ext:
                return _result("a configuration root", "cf-validate", path)
            return None
        if tn in TYPE_HINTS:
            family, skill = TYPE_HINTS[tn]
        else:
            family, skill = "a metadata object", "meta-validate"
    elif ((root_name == "document" and root_ns == MXL_NS)
          or (root_name == "SpreadsheetDocument" and root_ns == MXL_DOC_NS)):
        family, skill = "a spreadsheet document", "mxl-validate"
    elif root_name.lower() in ROOT_HINTS:
        family, skill = ROOT_HINTS[root_name.lower()]
    else:
        return None
    return _result(family, skill, path)


def _result(family, skill, path):
    invoke = f'use /{skill} "{path}"' if path else f'use /{skill}'
    return {
        "family": family,
        "skill": skill,
        "error": f"1. Wrong validator: this is {family} — {invoke}",
        "warning": (f"1. Wrong validator: this is {family} — {invoke}; "
                    "only the basic structure was checked here"),
    }


def file_hint(path):
    """Parse the file root with a safe parser (no DTD, no network) and return the hint."""
    if not path or not os.path.isfile(path):
        return None
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True,
                                 load_dtd=False, huge_tree=False)
        root = etree.parse(path, parser).getroot()
    except Exception:
        return None
    return foreign_validator_hint(root, path)


if __name__ == "__main__":
    sys.exit(0)
