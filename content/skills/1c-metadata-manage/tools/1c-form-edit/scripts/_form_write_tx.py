"""_form_write_tx.py — bounded two-file transaction for form-edit (private helper).

A form edit may change `Form.xml` *and* `Form/Module.bsl`. The canon order is: every check
first, then the writes. This helper makes the write phase explicit and bounded:

  * every target is confined to the form directory: a target that resolves outside, or a
    target that *is* a symlink or a hard link, is refused before anything is written. A
    symlinked *ancestor* that resolves inside the form directory is allowed — the form may
    legitimately live behind an internal link, and the confinement check works on resolved
    paths;
  * the previous content is read up front — a *missing* file is the only case treated as
    "absent"; any other read error aborts the run before the first write, so a rollback can
    never delete a file that existed;
  * new content is staged next to the target and moved into place with `os.replace`, so a
    reader never sees a half-written file;
  * if a later `os.replace` fails, the already replaced targets are restored from staged
    copies of their original bytes. When even that fails, the original bytes are written to a
    `.recover` artifact next to the target and the failure is reported — never swallowed.

The transaction is bounded, not crash-atomic: staging happens next to each target, so every
individual `os.replace` stays on one file system (a mount *under* the form directory can still
make the *other* file a different one — that is handled as a replace error and rolled back, not
rejected up front), and a crash between the two replaces leaves the run half-applied with the
staged copies on disk. There is no distributed or crash-recovery guarantee.

The module is small on purpose: it knows nothing about XML or BSL.
"""

import os
import tempfile


class WriteError(Exception):
    """A write that could not be performed; *details* carries what to tell the user."""

    def __init__(self, message, details=None, recoveries=None):
        Exception.__init__(self, message)
        self.details = details or []
        self.recoveries = recoveries or []


def _real(path):
    return os.path.realpath(os.path.abspath(path))


def check_targets(base_dir, targets):
    """Refuse a target that is outside *base_dir*, a symlink or a hard link."""
    base = _real(base_dir)
    problems = []
    seen = {}
    for path in targets:
        real = _real(path)
        if real != base and not real.startswith(base + os.sep):
            problems.append(f"{path}: цель вне каталога формы ({real}) — запись отклонена")
            continue
        if real in seen:
            problems.append(f"{path}: та же цель, что и {seen[real]} — планы нужно объединить")
            continue
        seen[real] = path
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            problems.append(f"{path}: состояние файла не прочитать ({type(exc).__name__})")
            continue
        if os.path.islink(path):
            problems.append(f"{path}: символическая ссылка — запись отклонена")
        elif info.st_nlink > 1:
            problems.append(f"{path}: жёсткая ссылка (st_nlink > 1) — запись отклонена")
        elif not os.path.isfile(path):
            problems.append(f"{path}: не обычный файл — запись отклонена")
    return problems


def _read_original(path):
    """(bytes, None) for an existing file, (None, None) when absent; raises WriteError."""
    try:
        with open(path, "rb") as handle:
            return handle.read(), None
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        raise WriteError(
            f"не удалось прочитать текущее содержимое {path} ({type(exc).__name__}) — "
            "запись отменена, файлы не изменены")


def _stage(directory, payload, mode):
    handle, staged = tempfile.mkstemp(dir=directory, prefix=".form-edit-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(staged, mode)
        return staged
    except BaseException:
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise


def _keep_backup(backup, target):
    """Move the already staged original bytes next to the target as a `.recover` file."""
    directory = os.path.dirname(target) or "."
    name = os.path.join(directory, os.path.basename(target) + ".recover")
    suffix = 1
    while os.path.exists(name):
        name = os.path.join(directory, f"{os.path.basename(target)}.{suffix}.recover")
        suffix += 1
    try:
        os.replace(backup, name)
        return name
    except OSError:
        return None


def commit(base_dir, writes):
    """Write *(path, bytes)* pairs as one bounded transaction.

    Raises :class:`WriteError` before the first write for any confinement or read problem and
    after a failed commit when the previous state could not be restored (``recoveries`` then
    lists ``(path, artifact)`` pairs)."""
    paths = [path for path, _payload in writes]
    problems = check_targets(base_dir, paths)
    if problems:
        raise WriteError("запись отклонена до первого изменения", details=problems)

    originals = {}
    modes = {}
    for path in paths:
        originals[path], _ = _read_original(path)
        try:
            modes[path] = os.stat(path).st_mode & 0o7777
        except OSError:
            modes[path] = None

    staged = {}
    backups = {}
    replaced = []
    protected_backups = set()
    try:
        for path, payload in writes:
            staged[path] = _stage(os.path.dirname(path) or ".", payload, modes.get(path))
            if originals[path] is not None:
                backups[path] = _stage(os.path.dirname(path) or ".", originals[path],
                                       modes.get(path))
        for path, _payload in writes:
            os.replace(staged[path], path)
            replaced.append(path)
    except BaseException as exc:
        recoveries = []
        failed = []
        for path in reversed(replaced):
            original = originals[path]
            try:
                if original is None:
                    os.unlink(path)
                else:
                    os.replace(backups[path], path)
            except OSError as restore_exc:
                # Restoring failed. The staged backup *is* the original content: keep it,
                # never delete it. Rename it to a `.recover` name when possible (no new copy,
                # no extra write that could fail); otherwise leave it where it stands and
                # report that path.
                kept = None
                note = ""
                if original is not None:
                    backup = backups.get(path)
                    if backup and os.path.exists(backup):
                        kept = _keep_backup(backup, path)
                        protected_backups.add(backup)
                        if kept is None:
                            kept = backup
                            note = " (резервная копия оставлена на месте)"
                failed.append(f"{path}: восстановление не удалось "
                              f"({type(restore_exc).__name__})"
                              + (f", исходные байты сохранены в {kept}{note}" if kept
                                 else ", исходные байты сохранить не удалось"))
                if kept:
                    recoveries.append((path, kept))
        for name in list(staged.values()) + [name for name in backups.values()
                                              if name not in protected_backups]:
            try:
                if os.path.exists(name):
                    os.unlink(name)
            except OSError:
                pass
        if failed:
            raise WriteError(
                f"запись не завершена ({type(exc).__name__}) и откат не удался — файлы могут "
                "быть в промежуточном состоянии, см. сообщение ниже",
                details=failed, recoveries=recoveries)
        if isinstance(exc, WriteError):
            raise
        raise WriteError(f"запись не завершена ({type(exc).__name__}) — изменения отменены")

    for name in list(staged.values()) + list(backups.values()):
        try:
            if os.path.exists(name):
                os.unlink(name)
        except OSError:
            pass
    return len(writes)
