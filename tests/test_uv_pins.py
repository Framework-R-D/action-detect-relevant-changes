"""Keep the CI tool installer on the fixed uv release."""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

import yaml


class UVPinTests(unittest.TestCase):
    """Require the manifest and lock to retain the uv security fix."""

    def test_manifest_requires_fixed_uv(self) -> None:
        """Reject a manifest that restores the vulnerable installer."""
        tools = Path(__file__).resolve().parents[1] / ".github/format-tools"
        manifest = tomllib.loads((tools / "pyproject.toml").read_text())
        self.assertIn("uv==0.13.4", manifest["project"]["dependencies"])

    def test_lock_resolves_fixed_uv(self) -> None:
        """Reject a stale lock even when the manifest has been corrected."""
        tools = Path(__file__).resolve().parents[1] / ".github/format-tools"
        lock = tomllib.loads((tools / "uv.lock").read_text())
        versions = {package["version"] for package in lock["package"] if package["name"] == "uv"}
        self.assertEqual(versions, {"0.13.4"})

    def test_test_bootstrap_ignores_target_policy(self) -> None:
        """Do not let a target manifest select the test job's uv installer."""
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.safe_load((root / ".github/workflows/ci.yaml").read_text())
        steps = workflow["jobs"]["guardrail-test"]["steps"]
        installers = [
            step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv@")
        ]
        self.assertEqual(len(installers), 1)
        install = installers[0]
        self.assertEqual(
            install["with"]["version-file"], "workflow-tools/.github/format-tools/pyproject.toml"
        )
        self.assertNotIn("version", install["with"])
        trusted = [step for step in steps if step.get("with", {}).get("path") == "workflow-tools"]
        self.assertEqual(len(trusted), 1)
        checkout = trusted[0]
        self.assertTrue(checkout.get("uses", "").startswith("actions/checkout@"))
        self.assertLess(steps.index(checkout), steps.index(install))
        self.assertEqual(checkout["with"]["repository"], "${{ github.repository }}")
        self.assertEqual(checkout["with"]["ref"], "${{ github.workflow_sha }}")
        self.assertEqual(checkout["with"]["sparse-checkout"], ".github/format-tools")
        self.assertIs(checkout["with"]["persist-credentials"], False)
