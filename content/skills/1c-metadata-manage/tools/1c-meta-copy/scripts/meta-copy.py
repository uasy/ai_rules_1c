#!/usr/bin/env python3
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.
# Local: clean-room Python port; shared implementation in metadata_operations.
"""Copy an exported metadata object, regenerate UUIDs and register the copy."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_common'))
from metadata_operations import main

if __name__ == '__main__':
    sys.exit(main('meta-copy'))
