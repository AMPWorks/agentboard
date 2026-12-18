# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Every code file carries the two SPDX lines from .copyright.toml.

A code file is a tracked `.py`, `.sh` or `.swift` file, or any tracked file
starting with a `#!` line, that no `exclude` glob in .copyright.toml matches.
Both lines must sit in its first 30 lines and name exactly the configured
year, owner and licence id. Also checks that every file matching an
`annotate` glob is listed in REUSE.toml, the licence files, and that
Package.swift still starts with its tools-version line.

Set AGENTBOARD_COPYRIGHT_AUDIT to the path of the owner's copyright-audit.py
to also run its full `check` (REUSE.toml block, stale headers, coverage);
without it that test is skipped.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if sys.version_info < (3, 11):
    raise unittest.SkipTest(
        f"AgentBoard's tests require Python >= 3.11 (this is {sys.version.split()[0]})"
    )
import tomllib  # noqa: E402

# Resolved at import: the test helpers repoint HOME and the cwd later.
ROOT = Path(__file__).resolve().parents[2]
AUDIT = os.environ.get("AGENTBOARD_COPYRIGHT_AUDIT", "")

CODE_SUFFIXES = (".py", ".sh", ".swift")
SCAN_LINES = 30
# The tags are spelled apart so `reuse lint` doesn't read this file's
# patterns as its own (invalid) licence expression and notice.
CR_TAG = "SPDX-" + "FileCopyrightText"
ID_TAG = "SPDX-" + "License-Identifier"
_COPYRIGHT_RE = re.compile(CR_TAG + r":\s*(.*?)\s*$")
_LICENSE_RE = re.compile(ID_TAG + r":\s*(.*?)\s*$")


def glob_regex(pattern):
    """A gitignore-style glob as a regex over repo-relative POSIX paths:
    `**/` matches zero or more directories, `**` anything, `*` and `?`
    stay inside one path segment. The same rules copyright-audit.py uses."""
    parts = []
    for token in re.split(r"(\*\*/|\*\*|\*|\?)", pattern):
        if token == "**/":
            parts.append("(?:.*/)?")
        elif token == "**":
            parts.append(".*")
        elif token == "*":
            parts.append("[^/]*")
        elif token == "?":
            parts.append("[^/]")
        elif token:
            parts.append(re.escape(token))
    return re.compile("".join(parts) + r"\Z")


def load_config(root):
    with open(root / ".copyright.toml", "rb") as f:
        cfg = tomllib.load(f)
    cfg["year"] = str(cfg["year"])
    cfg["exclude"] = [glob_regex(g) for g in cfg.get("exclude", [])]
    cfg["annotate"] = [glob_regex(g) for g in cfg.get("annotate", [])]
    return cfg


def unannotated(root, cfg, files):
    """Files matching an `annotate` glob (and no `exclude`) that no REUSE.toml
    annotation path covers: a new image or .jsonl before `apply` lists it."""
    with open(root / "REUSE.toml", "rb") as f:
        reuse = tomllib.load(f)
    covered = []
    for ann in reuse.get("annotations", []):
        paths = ann.get("path", [])
        covered += [glob_regex(g) for g in ([paths] if isinstance(paths, str) else paths)]
    return [rel for rel in files
            if any(p.match(rel) for p in cfg["annotate"])
            and not any(p.match(rel) for p in cfg["exclude"])
            and not any(p.match(rel) for p in covered)]


def is_code(root, rel):
    if rel.endswith(CODE_SUFFIXES):
        return True
    path = root / rel
    if path.is_symlink() or not path.is_file():
        return False
    with open(path, "rb") as f:
        return f.read(2) == b"#!"


def header_problem(text, cfg):
    """None when the first SCAN_LINES lines hold both configured SPDX lines,
    else what is wrong."""
    want_cr = f"{cfg['year']} {cfg['owner']}"
    crs, ids = [], []
    for line in text.splitlines()[:SCAN_LINES]:
        m = _COPYRIGHT_RE.search(line)
        if m:
            crs.append(m.group(1))
        m = _LICENSE_RE.search(line)
        if m:
            ids.append(m.group(1))
    if not crs:
        return "no SPDX-FileCopyrightText line"
    if want_cr not in crs:
        return f"SPDX-FileCopyrightText is {crs[0]!r}, not {want_cr!r}"
    if not ids:
        return "no SPDX-License-Identifier line"
    if cfg["license"] not in ids:
        return f"SPDX-License-Identifier is {ids[0]!r}, not {cfg['license']!r}"
    return None


def problems(root, cfg, files):
    """`path: reason` for each code file in `files` missing its header."""
    out = []
    for rel in files:
        if any(p.match(rel) for p in cfg["exclude"]) or not is_code(root, rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            out.append(f"{rel}: unreadable ({e})")
            continue
        why = header_problem(text, cfg)
        if why:
            out.append(f"{rel}: {why}")
    return out


def tracked_files(root):
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                           capture_output=True, text=True)
    except FileNotFoundError:  # no git on PATH: treated as not a checkout
        return None
    if r.returncode != 0:
        return None
    return [p for p in r.stdout.split("\0") if p]


class RepoHeadersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = tracked_files(ROOT)
        if not cls.files:
            raise unittest.SkipTest(f"{ROOT} is not a git checkout")
        cls.cfg = load_config(ROOT)

    def test_every_code_file_carries_the_header(self):
        found = problems(ROOT, self.cfg, self.files)
        self.assertEqual(found, [], "files without the .copyright.toml SPDX lines "
                         "(run copyright-audit.py apply, or add the two lines by hand):\n"
                         + "\n".join(found))

    def test_annotated_files_are_listed_in_reuse_toml(self):
        found = unannotated(ROOT, self.cfg, self.files)
        self.assertEqual(found, [], "files matching .copyright.toml's annotate but not in "
                         "REUSE.toml (run copyright-audit.py apply, or CI's reuse lint "
                         "fails):\n" + "\n".join(found))

    def test_licence_files_name_the_owner_and_licence(self):
        owner, lic = self.cfg["owner"], self.cfg["license"]
        texts = [(ROOT / n).read_text(encoding="utf-8")
                 for n in ("LICENSE", "NOTICE") if (ROOT / n).is_file()]
        self.assertTrue(any(owner in t for t in texts),
                        f"neither LICENSE nor NOTICE names {owner!r}")
        self.assertTrue((ROOT / "LICENSES" / f"{lic}.txt").is_file(),
                        f"LICENSES/{lic}.txt is missing (reuse download {lic})")

    def test_package_swift_starts_with_tools_version(self):
        first = (ROOT / "app" / "Package.swift").read_text(encoding="utf-8").splitlines()[0]
        self.assertTrue(first.startswith("// swift-tools-version"),
                        f"app/Package.swift line 1 is {first!r}; SwiftPM needs the "
                        "tools-version line first, above the SPDX lines")


class HeaderRulesTest(unittest.TestCase):
    CFG = {"owner": "AMP Works, LLC", "year": "2026", "license": "Apache-2.0"}
    HEADER = f"# {CR_TAG}: 2026 AMP Works, LLC\n# {ID_TAG}: Apache-2.0\n"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentboard-copyright-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def cfg(self, exclude=()):
        return {**self.CFG, "exclude": [glob_regex(g) for g in exclude]}

    def write(self, rel, text):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return rel

    def test_glob_rules(self):
        cases = [
            ("vendor/**", "vendor/a/b.py", True),
            ("vendor/**", "src/vendor/a.py", False),
            ("**/gen/*.py", "gen/a.py", True),
            ("**/gen/*.py", "x/y/gen/a.py", True),
            ("**/gen/*.py", "gen/sub/a.py", False),
            ("*.py", "a.py", True),
            ("*.py", "d/a.py", False),
            ("a?.sh", "ab.sh", True),
            ("a?.sh", "a/.sh", False),
            ("a.b", "axb", False),
        ]
        for pattern, path, want in cases:
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(bool(glob_regex(pattern).match(path)), want)

    def test_excluded_file_without_header_passes(self):
        rel = self.write("vendor/lib.py", "x = 1\n")
        self.assertEqual(problems(self.tmp, self.cfg(["vendor/**"]), [rel]), [])
        self.assertEqual(problems(self.tmp, self.cfg(), [rel]),
                         ["vendor/lib.py: no SPDX-FileCopyrightText line"])

    def test_code_files_are_found_by_suffix_or_shebang(self):
        files = [self.write("a.py", "x = 1\n"), self.write("b.sh", "true\n"),
                 self.write("c.swift", "let x = 1\n"), self.write("tool", "#!/bin/sh\ntrue\n"),
                 self.write("notes.txt", "x\n"), self.write("data", "plain\n")]
        self.assertEqual([p.split(":")[0] for p in problems(self.tmp, self.cfg(), files)],
                         ["a.py", "b.sh", "c.swift", "tool"])

    def test_header_after_shebang_and_swift_style_pass(self):
        files = [self.write("tool", "#!/usr/bin/env python3\n" + self.HEADER + "\nx = 1\n"),
                 self.write("Package.swift", "// swift-tools-version:6.0\n"
                            + self.HEADER.replace("# ", "// ") + "\nimport PackageDescription\n")]
        self.assertEqual(problems(self.tmp, self.cfg(), files), [])

    def test_wrong_owner_year_licence_or_position_fail(self):
        bad = {
            "owner.py": self.HEADER.replace("AMP Works, LLC", "AMPWorks Studios"),
            "year.py": self.HEADER.replace("2026", "2025"),
            "licence.py": self.HEADER.replace("Apache-2.0", "MIT"),
            "late.py": "\n" * SCAN_LINES + self.HEADER,
            "half.py": self.HEADER.splitlines(keepends=True)[0],
        }
        files = [self.write(rel, text + "x = 1\n") for rel, text in bad.items()]
        found = problems(self.tmp, self.cfg(), files)
        self.assertEqual([p.split(":")[0] for p in found], list(bad))

    def test_unlisted_annotated_file_is_reported(self):
        self.write("REUSE.toml", 'version = 1\n[[annotations]]\npath = ["*.md", "img/a.png"]\n')
        cfg = {**self.cfg(["vendor/**"]), "annotate": [glob_regex("**/*.png")]}
        files = ["img/a.png", "img/b.png", "vendor/c.png", "README.md"]
        self.assertEqual(unannotated(self.tmp, cfg, files), ["img/b.png"])

    def test_real_file_with_a_header_line_deleted_fails_by_name(self):
        rel = "core/tests/test_copyright_headers.py"
        lines = (ROOT / rel).read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [ln for ln in lines if ID_TAG not in ln]
        self.write(rel, "".join(kept))
        cfg = load_config(ROOT)
        self.assertEqual(problems(self.tmp, cfg, [rel]),
                         [f"{rel}: no SPDX-License-Identifier line"])


@unittest.skipUnless(AUDIT and os.path.isfile(AUDIT),
                     "set AGENTBOARD_COPYRIGHT_AUDIT to copyright-audit.py to run its check")
class AuditToolTest(unittest.TestCase):
    def test_audit_tool_check_passes(self):
        if tracked_files(ROOT) is None:
            self.skipTest(f"{ROOT} is not a git checkout")
        r = subprocess.run([sys.executable, AUDIT, "check", "--repo", str(ROOT)],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_tool_and_problems_agree_on_exclude(self):
        """Catches drift between glob_regex and the tool's own exclude glob."""
        tmp = Path(tempfile.mkdtemp(prefix="agentboard-copyright-audit-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / ".copyright.toml").write_text(
            'owner = "AMP Works, LLC"\nyear = "2026"\nlicense = "Apache-2.0"\n'
            'exclude = ["vendor/**", "**/gen/*.py"]\n')
        files = ["vendor/a/v.py", "gen/g.py", "x/gen/g.py", "x/gen/sub/s.py",
                 "src/vendor/m.py", "src/m.py", "top.sh"]
        for rel in files:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text("x = 1\n")
        try:
            for cmd in (["init", "-q"], ["add", "-A"]):
                subprocess.run(["git", "-C", str(tmp), *cmd], check=True, capture_output=True)
        except (FileNotFoundError, subprocess.CalledProcessError) as e:
            self.skipTest(f"git is not available ({e})")
        r = subprocess.run([sys.executable, AUDIT, "check", "--repo", str(tmp)],
                           capture_output=True, text=True, timeout=120)
        tool = sorted(ln.split(": ", 1)[1] for ln in r.stdout.splitlines()
                      if ln.startswith("missing header: "))
        ours = sorted(p.split(":")[0] for p in problems(tmp, load_config(tmp), files))
        self.assertEqual(ours, ["src/m.py", "src/vendor/m.py", "top.sh", "x/gen/sub/s.py"])
        self.assertEqual(tool, ours, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
