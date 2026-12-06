#!/usr/bin/env python3
# cfe-transfer (S1b/S2a partial Python port) — report file safety.
# The report file is a user path, but it must never write into the extension or
# configuration tree, never be a symlink, and never share an inode with an input
# source file (a hardlink would change the source while the snapshot is read).
# Licence and attribution: NOTICE.md of the 1c-metadata-manage skill.

import os
import stat
import tempfile


class UnsafeOutFile(Exception):
    pass


def _real(path):
    return os.path.realpath(os.path.abspath(path))


def protected_inputs(ext_dirs, cfg_dir):
    roots = []
    for root in list(ext_dirs) + [cfg_dir]:
        if root and _real(root) not in roots:
            roots.append(_real(root))
    files = set()
    inodes = set()
    for root in roots:
        for dirpath, _dirs, names in os.walk(root):
            for name in names:
                path = os.path.join(dirpath, name)
                try:
                    info = os.stat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    files.add(_real(path))
                    inodes.add((info.st_dev, info.st_ino))
    return roots, files, inodes


def guard_out_file(out_path, ext_dirs, cfg_dir):
    """Resolve and check -OutFile before the first report byte is written."""
    if not out_path:
        return None
    raw = os.path.abspath(out_path)
    if os.path.islink(raw):
        raise UnsafeOutFile("-OutFile is a symbolic link: %s" % raw)
    real = _real(raw)
    roots, files, inodes = protected_inputs(ext_dirs, cfg_dir)
    for root in roots:
        try:
            inside = os.path.commonpath([root, real]) == root
        except ValueError:
            inside = False
        if inside:
            raise UnsafeOutFile("-OutFile is inside the extension/configuration tree: %s"
                                % real)
    if real in files:
        raise UnsafeOutFile("-OutFile is an input source file: %s" % real)
    base = os.path.basename(real).lower()
    if base == "configuration.xml" or base.endswith(".bsl"):
        raise UnsafeOutFile("-OutFile must not be named %s" % os.path.basename(real))
    if os.path.lexists(real):
        info = os.stat(real)
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeOutFile("-OutFile is not a regular file: %s" % real)
        if (info.st_dev, info.st_ino) in inodes:
            raise UnsafeOutFile("-OutFile is a hardlink to an input source file: %s"
                                % real)
    return real


def write_text(path, text):
    """Atomic report write: a failed write cannot truncate an existing report."""
    directory = os.path.dirname(path) or "."
    handle, temporary = tempfile.mkstemp(prefix=".cfe-transfer-", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8-sig", newline="") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise
