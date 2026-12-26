# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""The project's version, author, owner and licence read the same wherever
they are shown: the About window, `agentboard --version`, the app's
Info.plist, the README, NOTICE and .copyright.toml."""

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agentboard  # noqa: E402
from tests import swift_source  # noqa: E402
from tests.helpers import AgentBoardTestCase  # noqa: E402

import tomllib  # noqa: E402  (after agentboard, which rejects an old Python by name)

REPO = swift_source.REPO
CLI = REPO / "core" / "bin" / "agentboard"
ABOUT_INFO = swift_source.APP_SOURCES / "Support" / "AboutInfo.swift"
LICENSE_NAMES = {"Apache-2.0": "Apache License, Version 2.0"}


def about_constant(name):
    """The string (or URL string) `static let <name>` holds in AboutInfo.swift."""
    match = re.search(rf'static let {name} = (?:URL\(string: )?"([^"]*)"', ABOUT_INFO.read_text())
    if not match:
        raise AssertionError(f"no string constant {name} in {ABOUT_INFO.name}")
    return match.group(1)


def readme_license_section():
    return (REPO / "README.md").read_text().split("\n## License\n", 1)[1]


class AboutParityTests(AgentBoardTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with open(REPO / ".copyright.toml", "rb") as f:
            cfg = tomllib.load(f)
        cls.copyright = f"Copyright {cfg['year']} {cfg['owner']}"
        cls.license = LICENSE_NAMES[cfg["license"]]
        cls.build_app = (REPO / "scripts" / "build-app.sh").read_text()

    def _version_output(self):
        home = Path(os.environ["AGENTBOARD_HOME"])
        before = sorted(home.rglob("*")) if home.exists() else None
        r = subprocess.run([sys.executable, str(CLI), "--version"],
                           capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(sorted(home.rglob("*")) if home.exists() else None, before,
                         "--version must not create anything in the data directory")
        return r.stdout.splitlines()

    def test_version_prints_each_fact_on_its_own_line(self):
        self.assertEqual(self._version_output(), [
            f"AgentBoard {agentboard.__version__}",
            about_constant("authorLine"),
            self.copyright,
            f"Licensed under the {self.license}",
            about_constant("licenseURL"),
        ])

    def test_owner_year_and_licence_agree(self):
        self.assertEqual(about_constant("copyright"), self.copyright)
        self.assertEqual(about_constant("licenseName"), self.license)
        self.assertIn(self.copyright, (REPO / "NOTICE").read_text().splitlines())
        plist = re.search(r"<key>NSHumanReadableCopyright</key>\s*<string>(.*?)</string>", self.build_app)
        sentence = f"{self.copyright}. Licensed under the {self.license}"
        self.assertEqual(plist.group(1), f"{sentence}.")
        self.assertIn(sentence, " ".join(readme_license_section().split()))

    def test_the_readme_credits_the_author_on_a_line_of_its_own(self):
        self.assertIn(f"{about_constant('authorLine')}.", readme_license_section().splitlines())

    def test_the_bundle_takes_its_version_from_the_core_package(self):
        for key in ("CFBundleVersion", "CFBundleShortVersionString"):
            with self.subTest(key=key):
                value = re.search(rf"<key>{key}</key>\s*<string>(.*?)</string>", self.build_app)
                self.assertEqual(value.group(1), "$CORE_VERSION")
        self.assertRegex(agentboard.__version__, r"\A\d+\.\d+\.\d+\Z")

    def test_the_changelog_has_an_entry_for_this_version(self):
        self.assertRegex((REPO / "CHANGELOG.md").read_text(),
                         rf"(?m)^## {re.escape(agentboard.__version__)}\b")


if __name__ == "__main__":
    unittest.main()
