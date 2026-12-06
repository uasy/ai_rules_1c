#!/usr/bin/env python3
"""Focused tests for the Python v8-xsd-fetch port (upstream 4a8f523).

Run: python -B tools/tests/v8-xsd-fetch-python-regression.py

The GitHub layer is replaced with an in-memory repository: the commits API, the
recursive tree listing and every raw download are served from fixtures, so no
test reaches the network or downloads ~600 KB per version. Exercised through the
real main(): version validation before the network, ref -> commit resolution and
a refused truncated listing, the schema-directory precedence (-OutPath, .dev.env
V8_XSD_PATH, .v8-project.json xsdPath, .v8-xsd), -List, -Force / kept files,
source.json (per-version origin, manual directories, stale entries),
.gitignore + README, path confinement of a repository-supplied name, symlink
confinement of a version directory and of source.json / .gitignore / README.md,
and a download failure that leaves no partial or truncated .xsd.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "content/skills/1c-metadata-manage/tools/1c-v8-xsd-fetch/scripts/v8-xsd-fetch.py"

_spec = importlib.util.spec_from_file_location("v8_xsd_fetch_under_test", SCRIPT)
fetch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
COMMIT_C = "c" * 40


class Capture(io.StringIO):
    def reconfigure(self, **_kwargs):
        pass


class FakeRepo:
    """A minimal GitHub API: commits -> tree -> raw files, all in memory."""

    def __init__(self, commit=COMMIT_A, paths=(), files=None, truncated=False,
                 commit_reply=None):
        self.commit = commit
        self.paths = list(paths)
        self.files = dict(files or {})
        self.truncated = truncated
        self.commit_reply = commit_reply
        self.calls = []

    def get(self, url, accept=None):
        self.calls.append(("get", url, accept))
        if "/commits/" in url:
            if self.commit_reply is not None:
                return self.commit_reply
            return (self.commit + "\n").encode("utf-8")
        if "/git/trees/" in url:
            self.assert_commit(url)
            return json.dumps({
                "truncated": self.truncated,
                "tree": [{"path": path, "type": "blob"} for path in self.paths],
            }).encode("utf-8")
        raise AssertionError("unexpected API URL: %s" % url)

    def download(self, url):
        self.calls.append(("download", url, None))
        for path, data in self.files.items():
            if url.endswith("/" + path):
                return data
        raise OSError("404 for %s" % url)

    def assert_commit(self, url):
        if self.commit not in url:
            raise AssertionError("tree requested for an unresolved commit: %s" % url)

    def downloads(self):
        return [url for kind, url, _accept in self.calls if kind == "download"]


def tree_paths(*paths):
    return ["schemas/designer/%s" % path for path in paths]


class FetchTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="v8 xsd fetch ")
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self._cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self._cwd)

    def invoke(self, repo, *args, cwd=None):
        out, err = Capture(), Capture()
        os.chdir(str(cwd or self.root))
        try:
            with mock.patch.object(fetch, "http_get", repo.get), \
                    mock.patch.object(fetch, "http_download", repo.download), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = fetch.main([str(arg) for arg in args])
                except SystemExit as exc:
                    code = exc.code
        finally:
            os.chdir(self._cwd)
        return code, out.getvalue(), err.getvalue()

    def source(self, target):
        return json.loads((Path(target) / "source.json").read_text(encoding="utf-8"))

    # --- argument and repository checks -----------------------------------
    def test_invalid_version_is_refused_before_any_network_call(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-Versions", "2.x", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("неверная версия формата '2.x'", err)
        self.assertEqual([], repo.calls)
        self.assertFalse(target.exists())

    def test_ref_that_is_not_a_commit_sha_is_refused(self):
        repo = FakeRepo(commit_reply=b"main\n", paths=tree_paths("2.20/a.xsd"))
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("не SHA коммита", err)
        self.assertIn("Скачайте вручную", err)
        self.assertFalse(target.exists())

    def test_truncated_tree_is_refused(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"), truncated=True)
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("truncated", err)
        self.assertFalse(target.exists())

    def test_requested_version_must_exist_in_the_repository(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd", "2.21/b.xsd"))
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-Versions", "2.19", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("версии 2.19 нет", err)
        self.assertIn("(есть: 2.20, 2.21)", err)
        self.assertFalse(target.exists())

    def test_a_target_that_is_a_file_is_refused_before_any_network_call(self):
        target = self.root / "out"
        target.write_text("x", encoding="utf-8")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        code, _out, err = self.invoke(repo, "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("— это файл", err)
        self.assertEqual([], repo.calls)

    # --- download and provenance ------------------------------------------
    def test_fetch_writes_schemas_and_canonical_provenance(self):
        paths = tree_paths("2.20/a.xsd", "2.20/b.xsd")
        repo = FakeRepo(commit=COMMIT_B, paths=paths,
                        files={path: ("<%s/>" % path.split("/")[-1]).encode("utf-8")
                               for path in paths})
        target = self.root / "out"
        code, out, err = self.invoke(repo, "-Versions", "2.20;2.20", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertEqual(b"<a.xsd/>", (target / "2.20" / "a.xsd").read_bytes())
        self.assertEqual(b"<b.xsd/>", (target / "2.20" / "b.xsd").read_bytes())
        self.assertEqual(2, len(repo.downloads()))

        text = (target / "source.json").read_text(encoding="utf-8")
        fetched = re.search(r'"fetched": "([^"]+)"', text).group(1)
        self.assertEqual(
            '{\n  "repository": "https://github.com/yellow-hammer/namespace-forest",\n'
            '  "versions": {\n'
            '    "2.20": { "ref": "main", "commit": "%s", "fetched": "%s" }\n'
            "  }\n}\n" % (COMMIT_B, fetched),
            text)
        self.assertRegex(self.source(target)["versions"]["2.20"]["fetched"],
                         r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        self.assertEqual(
            "# XSD-схемы платформы 1С (собственность ООО «1С-Софт») в Git не добавляются\n*\n",
            (target / ".gitignore").read_text(encoding="utf-8"))
        template = SCRIPT.parent.parent / "templates" / "README.md"
        self.assertEqual(template.read_bytes(), (target / "README.md").read_bytes())
        self.assertIn("  2.20: скачано 2\n", out)
        self.assertIn("Схемы: %s (скачано файлов: 2)" % target, out)

    def test_list_shows_versions_and_downloads_nothing(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd", "2.20/b.xsd", "2.21/c.xsd"))
        target = self.root / "out"
        (target / "2.20").mkdir(parents=True)
        code, out, err = self.invoke(repo, "-List", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertEqual([], repo.downloads())
        self.assertIn("Версии формата в yellow-hammer/namespace-forest@main:", out)
        self.assertIn("  2.20 — 2 схем  (есть локально)", out)
        self.assertIn("  2.21 — 1 схем", out)
        self.assertIn("Каталог схем: %s" % target, out)
        self.assertFalse((target / "source.json").exists())

    def test_download_failure_leaves_no_partial_file(self):
        paths = tree_paths("2.20/a.xsd", "2.20/b.xsd")
        repo = FakeRepo(paths=paths,
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("не удалось скачать schemas/designer/2.20/b.xsd", err)
        self.assertEqual(b"<a/>", (target / "2.20" / "a.xsd").read_bytes())
        self.assertFalse((target / "2.20" / "b.xsd").exists())
        self.assertFalse((target / "source.json").exists())

    def test_repository_file_name_is_confined_to_the_version_directory(self):
        repo = FakeRepo(paths=["schemas/designer/2.20/..\\evil.xsd"],
                        files={"schemas/designer/2.20/..\\evil.xsd": b"<x/>"})
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("недопустимое имя файла", err)
        self.assertFalse((self.root / "evil.xsd").exists())
        self.assertEqual([], list((target / "2.20").glob("*")))

    def test_existing_files_are_kept_and_their_origin_is_not_rewritten(self):
        a_path, b_path = "schemas/designer/2.20/a.xsd", "schemas/designer/2.21/b.xsd"
        first = FakeRepo(commit=COMMIT_A, paths=[a_path], files={a_path: b"<old/>"})
        target = self.root / "out"
        self.assertEqual(0, self.invoke(first, "-Versions", "2.20", "-OutPath", target)[0])
        committed = self.source(target)["versions"]["2.20"]
        self.assertEqual(COMMIT_A, committed["commit"])

        second = FakeRepo(commit=COMMIT_B, paths=[b_path], files={b_path: b"<new/>"})
        self.assertEqual(0, self.invoke(second, "-Versions", "2.21", "-OutPath", target)[0])

        third = FakeRepo(commit=COMMIT_C, paths=[a_path], files={a_path: b"<changed/>"})
        code, out, err = self.invoke(third, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertIn("  2.20: скачано 0, уже было 1", out)
        self.assertEqual([], third.downloads())
        self.assertEqual(b"<old/>", (target / "2.20" / "a.xsd").read_bytes())
        kept = self.source(target)["versions"]["2.20"]
        self.assertEqual(committed, kept)
        self.assertEqual(COMMIT_B, self.source(target)["versions"]["2.21"]["commit"])

        force = FakeRepo(commit=COMMIT_C, paths=[a_path], files={a_path: b"<changed/>"})
        code, out, err = self.invoke(force, "-Versions", "2.20", "-Force", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertIn("  2.20: скачано 1", out)
        self.assertEqual(b"<changed/>", (target / "2.20" / "a.xsd").read_bytes())
        self.assertEqual(COMMIT_C, self.source(target)["versions"]["2.20"]["commit"])

    def test_source_json_keeps_manual_versions_and_drops_stale_entries(self):
        repo = FakeRepo(commit=COMMIT_A, paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        target = self.root / "out"
        (target / "2.19").mkdir(parents=True)
        (target / "2.19" / "manual.xsd").write_bytes(b"<m/>")
        (target / "source.json").write_text(
            '{"repository": "https://github.com/yellow-hammer/namespace-forest",'
            ' "versions": {"2.18": {"ref": "old", "commit": "1", "fetched": "x"}}}',
            encoding="utf-8")
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(0, code, err)
        versions = self.source(target)["versions"]
        self.assertEqual({"ref": "", "commit": "", "fetched": ""}, versions["2.19"])
        self.assertEqual(COMMIT_A, versions["2.20"]["commit"])
        self.assertNotIn("2.18", versions)

    def test_existing_readme_and_gitignore_are_not_overwritten(self):
        repo = FakeRepo(commit=COMMIT_A, paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        target = self.root / "out"
        target.mkdir()
        (target / "README.md").write_text("custom readme", encoding="utf-8")
        (target / ".gitignore").write_text("custom ignore", encoding="utf-8")
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertEqual("custom readme", (target / "README.md").read_text(encoding="utf-8"))
        self.assertEqual("custom ignore", (target / ".gitignore").read_text(encoding="utf-8"))

    # --- symlink confinement ---------------------------------------------
    def symlink(self, target, link, directory=False):
        try:
            Path(link).symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable in this environment")

    def test_symlinked_version_directory_outside_root_is_refused(self):
        target = self.root / "out"
        target.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        self.symlink(outside, target / "2.20", directory=True)
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("ведёт за пределы каталога схем", err)
        self.assertEqual([], list(outside.iterdir()))
        self.assertFalse((target / ".gitignore").exists())
        self.assertFalse((target / "source.json").exists())

    def test_symlinked_version_directory_inside_root_still_downloads(self):
        target = self.root / "out"
        real = target / "real-2.20"
        real.mkdir(parents=True)
        self.symlink(real, target / "2.20", directory=True)
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(0, code, err)
        self.assertEqual(b"<a/>", (real / "a.xsd").read_bytes())
        self.assertEqual(COMMIT_A, self.source(target)["versions"]["2.20"]["commit"])

    def test_source_json_symlink_is_not_followed(self):
        target = self.root / "out"
        target.mkdir()
        sentinel = self.root / "sentinel.json"
        sentinel.write_text("SENTINEL", encoding="utf-8")
        self.symlink(sentinel, target / "source.json")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("символическая ссылка", err)
        self.assertEqual("SENTINEL", sentinel.read_text(encoding="utf-8"))
        self.assertFalse((target / ".gitignore").exists())
        self.assertFalse((target / "2.20").exists())

    def test_readme_symlink_is_not_followed(self):
        target = self.root / "out"
        target.mkdir()
        sentinel = self.root / "sentinel-readme.md"
        sentinel.write_text("SENTINEL", encoding="utf-8")
        self.symlink(sentinel, target / "README.md")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("символическая ссылка", err)
        self.assertEqual("SENTINEL", sentinel.read_text(encoding="utf-8"))
        self.assertFalse((target / ".gitignore").exists())
        self.assertFalse((target / "2.20").exists())

    def test_gitignore_symlink_is_not_followed(self):
        target = self.root / "out"
        target.mkdir()
        sentinel = self.root / "sentinel-gitignore"
        sentinel.write_text("SENTINEL", encoding="utf-8")
        self.symlink(sentinel, target / ".gitignore")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"),
                        files={"schemas/designer/2.20/a.xsd": b"<a/>"})
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("символическая ссылка", err)
        self.assertEqual("SENTINEL", sentinel.read_text(encoding="utf-8"))
        self.assertFalse((target / "2.20").exists())

    def test_unsafe_name_in_any_version_is_refused_before_any_write(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd")
                        + ["schemas/designer/2.21/..\\evil.xsd"])
        target = self.root / "out"
        code, _out, err = self.invoke(repo, "-Versions", "2.20", "-OutPath", target)
        self.assertEqual(1, code)
        self.assertIn("недопустимое имя файла", err)
        self.assertFalse(target.exists())
        self.assertEqual([], repo.downloads())

    def test_repository_version_keys_and_names_are_validated_strictly(self):
        out, err = Capture(), Capture()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit):
                fetch.validate_repo_entries({"../escape": []})
        self.assertIn("недопустимая версия формата", err.getvalue())
        out, err = Capture(), Capture()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit):
                fetch.validate_repo_entries({"2.20": [{"name": "a/b.xsd", "path": "p"}]})
        self.assertIn("недопустимое имя файла", err.getvalue())

    # --- schema directory precedence --------------------------------------
    def list_target(self, repo, *args, cwd=None):
        code, out, err = self.invoke(repo, "-List", *args, cwd=cwd)
        self.assertEqual(0, code, err)
        match = re.search(r"^Каталог схем: (.+)$", out, re.MULTILINE)
        self.assertIsNotNone(match, out)
        return Path(match.group(1))

    def test_out_path_wins_over_dev_env(self):
        (self.root / ".dev.env").write_text("V8_XSD_PATH=from-env\n", encoding="utf-8")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        target = self.list_target(repo, "-OutPath", self.root / "explicit")
        self.assertEqual((self.root / "explicit").resolve(), target.resolve())

    def test_v8_xsd_path_is_relative_to_the_dev_env_directory(self):
        nested = self.root / "project" / "sub"
        nested.mkdir(parents=True)
        (self.root / "project" / ".dev.env").write_text("V8_XSD_PATH=schemas\n",
                                                       encoding="utf-8")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        target = self.list_target(repo, cwd=nested)
        self.assertEqual((self.root / "project" / "schemas").resolve(), target.resolve())

    def test_v8_project_xsd_path_is_the_fallback(self):
        (self.root / ".v8-project.json").write_text('{"xsdPath": "myxsd"}',
                                                   encoding="utf-8")
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        target = self.list_target(repo)
        self.assertEqual((self.root / "myxsd").resolve(), target.resolve())

    def test_default_target_is_v8_xsd_next_to_the_project_markers(self):
        repo = FakeRepo(paths=tree_paths("2.20/a.xsd"))
        target = self.list_target(repo)
        self.assertEqual((self.root / ".v8-xsd").resolve(), target.resolve())


if __name__ == "__main__":
    unittest.main()
