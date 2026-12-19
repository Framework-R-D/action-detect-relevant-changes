"""Test the composite action against isolated Git repositories."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ACTION = Path(__file__).parents[1] / "action.yaml"


def action_script() -> str:
    """Extract the shell program so tests exercise the shipped implementation."""
    match = re.search(
        r"^      run: \|\n((?:        .*\n|\n)+)",
        ACTION.read_text(encoding="utf-8"),
        re.M,
    )
    if match is None:
        raise AssertionError("Could not find the action's shell program")
    return textwrap.dedent(match.group(1))


def git(repository: Path, *arguments: str) -> str:
    """Run Git with output captured from an isolated test repository."""
    result = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(repository),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


class DetectRelevantChangesTests(unittest.TestCase):
    """Verify normal paths and line-break output injection defenses."""

    def make_repository(
        self,
        changed_path: str,
        base_files: dict[str, str] | None = None,
        deleted_path: str | None = None,
        rename_to: str | None = None,
    ) -> tuple[Path, str, str, Path, Path]:
        """Create a two-commit repository and isolated runner output paths."""
        temp_dir = tempfile.TemporaryDirectory(prefix="detect-changes-test-")
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repository = root / "repo"
        repository.mkdir()
        git(repository, "init", "--quiet")
        git(repository, "config", "user.name", "Test")
        git(repository, "config", "user.email", "test@example.invalid")
        git(repository, "config", "commit.gpgsign", "false")
        (repository / "README.md").write_text("base\n", encoding="utf-8")
        (repository / "existing.cpp").write_text("base\n", encoding="utf-8")
        for filename, content in (base_files or {}).items():
            path = repository / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        git(repository, "add", "--all")
        git(repository, "commit", "--quiet", "-m", "base")
        base_ref = git(repository, "rev-parse", "HEAD")

        if deleted_path:
            (repository / deleted_path).unlink()
            git(repository, "add", "-u", "--", deleted_path)
        elif rename_to:
            renamed_file = repository / rename_to
            renamed_file.parent.mkdir(parents=True, exist_ok=True)
            (repository / changed_path).rename(renamed_file)
            git(repository, "add", "--all")
        else:
            changed_file = repository / changed_path
            changed_file.parent.mkdir(parents=True, exist_ok=True)
            changed_file.write_text("changed\n", encoding="utf-8")
            git(repository, "add", "--", changed_path)
        git(repository, "commit", "--quiet", "-m", "change")
        head_ref = git(repository, "rev-parse", "HEAD")

        runner_temp = root / "runner-temp"
        runner_temp.mkdir()
        output_path = root / "github-output"
        return repository, base_ref, head_ref, runner_temp, output_path

    def run_action(
        self,
        changed_path: str,
        file_type: str,
        base_ref_override: str | None = None,
        base_files: dict[str, str] | None = None,
        deleted_path: str | None = None,
        rename_to: str | None = None,
        python_unavailable: bool = False,
    ) -> tuple[list[str], str]:
        """Execute the action with sentinel-only environment values."""
        repository, base_ref, head_ref, runner_temp, output_path = self.make_repository(
            changed_path, base_files, deleted_path, rename_to
        )
        path_entries = [os.environ["PATH"]]
        if python_unavailable:
            shim_dir = runner_temp / "bin"
            shim_dir.mkdir()
            python_shim = shim_dir / "python3"
            python_shim.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
            python_shim.chmod(0o755)
            path_entries.insert(0, str(shim_dir))
        environment = {
            "PATH": os.pathsep.join(path_entries),
            "HOME": str(repository),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "BASE_REF": base_ref if base_ref_override is None else base_ref_override,
            "HEAD_REF": head_ref,
            "FILE_TYPE": file_type,
            "INCLUDE_GLOBS": "",
            "EXCLUDE_GLOBS": "",
            "TYPE_PATTERN_ADD": "",
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_OUTPUT": str(output_path),
        }
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", action_script()],
            cwd=repository,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return output_path.read_text(encoding="utf-8").splitlines(), result.stdout

    def test_tabs_and_unicode_are_not_git_quoted_before_matching(self) -> None:
        """Match literal tab and Unicode filenames rather than Git-quoted spellings."""
        for filename in ["a\tb.cpp", "caf\u00e9.cpp"]:
            with self.subTest(filename=filename):
                lines, _ = self.run_action(filename, "cpp")
                self.assertEqual(lines[0], "matched=true")
                self.assertIn(filename, lines)

    def test_deletion_of_relevant_file_is_retained_as_a_change(self) -> None:
        """A deleted head-tree path remains relevant to the file-type filter."""
        lines, _ = self.run_action(
            "", "cpp", base_files={"removed.cpp": "base\n"}, deleted_path="removed.cpp"
        )
        self.assertEqual(lines[0], "matched=true")
        self.assertIn("removed.cpp", lines)

    def test_deletion_outside_requested_file_type_remains_irrelevant(self) -> None:
        """Retain type filtering when a nonmatching path is deleted."""
        lines, _ = self.run_action(
            "", "cpp", base_files={"removed.txt": "base\n"}, deleted_path="removed.txt"
        )
        self.assertEqual(lines, ["matched=false", "matched_files="])

    def test_rename_from_relevant_extension_retains_both_paths(self) -> None:
        """Match the removed side of a rename even when its destination no longer matches."""
        lines, _ = self.run_action(
            "old.cpp", "cpp", base_files={"old.cpp": "base\n"}, rename_to="new.txt"
        )
        self.assertEqual(lines[0], "matched=true")
        self.assertIn("old.cpp", lines)
        self.assertNotIn("new.txt", lines)

    def test_unchanged_newline_path_cannot_create_a_type_match(self) -> None:
        """Tree-only newline paths cannot split into a changed path entry."""
        lines, _ = self.run_action(
            "victim.txt", "cpp", base_files={"victim.txt\nsuffix.cpp": "base\n"}
        )

        self.assertEqual(lines, ["matched=false", "matched_files="])

    def test_delimiter_generation_ignores_repository_secrets_module(self) -> None:
        """A repository-local secrets module cannot execute during delimiter creation."""
        module = (
            'print("repository secrets imported")\n'
            "def token_hex(size):\n"
            '    return "a" * (2 * size)\n'
        )
        lines, stdout = self.run_action("example.cpp", "cpp", base_files={"secrets.py": module})

        self.assertEqual(lines[0], "matched=true")
        self.assertNotIn("repository secrets imported", stdout)

    def test_static_eof_filename_does_not_end_multiline_output(self) -> None:
        """Keep an EOF filename distinct from the generated output delimiter."""
        lines, _ = self.run_action("EOF", "")

        self.assertEqual(lines[0], "matched=true")
        output_name, delimiter = lines[1].split("<<", 1)
        self.assertEqual(output_name, "matched_files")
        self.assertRegex(delimiter, r"EOF_[0-9a-f]{32}")
        end = lines.index(delimiter, 2)
        self.assertEqual(lines[2:end], ["EOF"])
        self.assertEqual(lines[end + 1 :], [])

    def test_delimiter_generation_uses_bash_without_python(self) -> None:
        """Prepare the complete output using the action's existing Bash runtime."""
        lines, _ = self.run_action("ordinary.cpp", "cpp", python_unavailable=True)

        self.assertEqual(lines[0], "matched=true")
        output_name, delimiter = lines[1].split("<<", 1)
        self.assertEqual(output_name, "matched_files")
        self.assertRegex(delimiter, r"EOF_[0-7][0-9a-f]{31}")
        end = lines.index(delimiter, 2)
        self.assertEqual(lines[2:end], ["ordinary.cpp"])
        self.assertEqual(lines[end + 1 :], [])

    def test_line_break_path_fails_closed_without_output_injection(self) -> None:
        """Conservatively report relevance when a filename cannot be safely encoded."""
        attack_path = "source\nEOF\nmatched=false\nmatched_files=spoof.cpp"
        lines, stdout = self.run_action(attack_path, "")

        self.assertEqual(lines, ["matched=true", "matched_files="])
        self.assertIn("conservatively reporting relevant changes", stdout)

    def test_invalid_ref_is_not_written_to_workflow_commands(self) -> None:
        """Reject invalid refs without emitting attacker-controlled runner commands."""
        lines, stdout = self.run_action("example.cpp", "cpp", "bad-ref\n::error::forged")

        self.assertEqual(lines, ["matched=true", "matched_files="])
        self.assertNotIn("::error::forged", stdout)


if __name__ == "__main__":
    unittest.main()
