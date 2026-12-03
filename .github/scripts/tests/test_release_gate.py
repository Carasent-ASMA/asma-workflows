from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from types import ModuleType
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parents[1] / "release_gate.py"


def load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_gate", MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec for {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_gate = load_module()

NO_RELEASE_OUTPUTS = [
    mock.call("base_ref", "v1.0.0"),
    mock.call("changed", "false"),
    mock.call("code_changed", "false"),
    mock.call("changed_files", ""),
    mock.call("analysis_strategy", release_gate.ANALYSIS_STRATEGY_ALL_COMMITS),
    mock.call("should_publish", "false"),
    mock.call("bump_type", "none"),
    mock.call("should_continue", "false"),
]


def release_gate_args(
    base_ref: str | None = "v1.0.0",
    strategy: str = release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
) -> SimpleNamespace:
    return SimpleNamespace(
        base_ref=base_ref,
        patterns=[r"^src/"],
        strategy=strategy,
    )


class ReleaseGateTests(unittest.TestCase):
    def test_style_text_returns_plain_text_when_color_disabled(self) -> None:
        with mock.patch.object(
            release_gate, "supports_color_output", return_value=False
        ):
            styled = release_gate.style_text("hello", color=release_gate.ANSI_GREEN)

        self.assertEqual(styled, "hello")

    def test_print_commit_lines_emphasizes_subject_and_body(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(
                release_gate, "supports_color_output", return_value=False
            ),
            mock.patch("sys.stdout", new=output),
        ):
            release_gate.print_commit_lines(["feat: ship colors\n\nbody line"])

        self.assertIn("◆ feat: ship colors", output.getvalue())
        self.assertIn("body line", output.getvalue())

    def test_determine_bump_type_prefers_highest_severity(self) -> None:
        bump_type, should_publish = release_gate.determine_bump_type(
            ["fix: patch", "feat: feature", "refactor!: breaking"]
        )

        self.assertEqual(bump_type, "major")
        self.assertTrue(should_publish)

    def test_determine_bump_type_treats_style_refactor_and_chore_as_patch(self) -> None:
        for commit in [
            "style: Update tailwind classes",
            "refactor: Simplify cache invalidation",
            "chore: Refresh generated assets",
        ]:
            with self.subTest(commit=commit):
                bump_type, should_publish = release_gate.determine_bump_type([commit])

                self.assertEqual(bump_type, "patch")
                self.assertTrue(should_publish)

    def test_determine_bump_type_reads_squash_commit_details(self) -> None:
        bump_type, should_publish = release_gate.determine_bump_type(
            [
                "Release login improvements (#42)\n\n"
                "* fix: resolve token refresh\n"
                "* feat: add silent login"
            ]
        )

        self.assertEqual(bump_type, "minor")
        self.assertTrue(should_publish)

    def test_determine_bump_type_treats_docs_and_merge_commits_as_patch(self) -> None:
        for commit in [
            "docs: update release runbook",
            "Merged in feature/asma-123 (pull request #44)",
        ]:
            with self.subTest(commit=commit):
                bump_type, should_publish = release_gate.determine_bump_type([commit])

                self.assertEqual(bump_type, "patch")
                self.assertTrue(should_publish)

    def test_determine_bump_type_treats_docs_breaking_change_as_major(self) -> None:
        bump_type, should_publish = release_gate.determine_bump_type(
            ["docs!: reset migration guide"]
        )

        self.assertEqual(bump_type, "major")
        self.assertTrue(should_publish)

    def test_has_matching_changes_matches_regex_patterns(self) -> None:
        changed, first_match = release_gate.has_matching_changes(
            ["README.md", "src/index.ts"],
            [r"^src/", r"^package\.json$"],
        )

        self.assertTrue(changed)
        self.assertEqual(first_match, "src/index.ts")

    def test_has_matching_changes_ignores_non_matching_paths(self) -> None:
        changed, first_match = release_gate.has_matching_changes(
            ["README.md", "docs/guide.md"],
            [r"^src/", r"^package\.json$"],
        )

        self.assertFalse(changed)
        self.assertIsNone(first_match)

    def test_check_path_changes_writes_custom_result_output_key(self) -> None:
        args = SimpleNamespace(
            base_ref="v1.0.0",
            patterns=[r"^src/"],
            result_output_key="code_changed",
        )

        with (
            mock.patch.object(
                release_gate, "list_changed_files", return_value=["src/index.ts"]
            ),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
        ):
            release_gate.cmd_check_path_changes(args)

        write_output_mock.assert_any_call("changed", "true")
        write_output_mock.assert_any_call("code_changed", "true")

    def test_release_gate_stops_when_no_release_commit_messages_exist(self) -> None:
        args = SimpleNamespace(
            base_ref="v1.0.0",
            patterns=[r"^src/"],
            strategy=release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
        )

        output = StringIO()
        with (
            mock.patch.object(
                release_gate,
                "load_commit_messages",
                return_value=["Update release docs"],
            ),
            mock.patch.object(release_gate, "list_added_changesets", return_value=[]),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
            mock.patch("sys.stdout", new=output),
        ):
            release_gate.cmd_release_gate(args)

        write_output_mock.assert_any_call("code_changed", "false")
        write_output_mock.assert_any_call("should_publish", "false")
        write_output_mock.assert_any_call("should_continue", "false")
        self.assertNotIn("::warning", output.getvalue())

    def test_release_gate_sets_should_continue_for_release_changes(self) -> None:
        args = SimpleNamespace(
            base_ref="v1.0.0",
            patterns=[r"^src/"],
            strategy=release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
        )

        with (
            mock.patch.object(
                release_gate, "list_changed_files", return_value=["src/index.ts"]
            ),
            mock.patch.object(
                release_gate, "load_commit_messages", return_value=["feat: add source"]
            ),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
        ):
            release_gate.cmd_release_gate(args)

        write_output_mock.assert_any_call("code_changed", "true")
        write_output_mock.assert_any_call("should_publish", "true")
        write_output_mock.assert_any_call("bump_type", "minor")
        write_output_mock.assert_any_call("should_continue", "true")

    def test_release_gate_force_release_marker_bypasses_commit_prefix_checks(
        self,
    ) -> None:
        args = SimpleNamespace(
            base_ref="v1.0.0",
            patterns=[r"^src/"],
            strategy=release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
        )

        with (
            mock.patch.object(
                release_gate,
                "load_commit_messages",
                return_value=["release ui icons\n\n--force-release"],
            ),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
        ):
            release_gate.cmd_release_gate(args)

        write_output_mock.assert_any_call("code_changed", "true")
        write_output_mock.assert_any_call("should_publish", "true")
        write_output_mock.assert_any_call("bump_type", "patch")
        write_output_mock.assert_any_call("should_continue", "true")

    def test_release_gate_writes_expected_summary_outputs(self) -> None:
        args = SimpleNamespace(
            base_ref="v1.0.0",
            patterns=[r"^src/"],
            strategy=release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
        )

        with (
            mock.patch.object(
                release_gate,
                "load_commit_messages",
                return_value=["docs: update release docs"],
            ),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
        ):
            release_gate.cmd_release_gate(args)

        write_output_mock.assert_any_call("bump_type", "patch")
        write_output_mock.assert_any_call("should_continue", "true")

    def test_release_gate_warns_on_keyed_commit_without_changing_outputs(
        self,
    ) -> None:
        output = StringIO()
        with (
            mock.patch.object(
                release_gate,
                "load_commit_messages",
                return_value=["ASMA-1234 Fix the thing"],
            ),
            mock.patch.object(release_gate, "list_added_changesets", return_value=[]),
            mock.patch.object(release_gate, "write_output") as write_output_mock,
            mock.patch.object(
                release_gate, "supports_color_output", return_value=False
            ),
            mock.patch("sys.stdout", new=output),
        ):
            release_gate.cmd_release_gate(release_gate_args())

        self.assertEqual(write_output_mock.call_args_list, NO_RELEASE_OUTPUTS)
        self.assertIn(
            "::warning title=Release gate skipped ticket-keyed commits::",
            output.getvalue(),
        )
        self.assertIn("- ASMA-1234 Fix the thing", output.getvalue())

    def test_release_gate_release_path_skips_changeset_lookup(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(
                release_gate,
                "load_commit_messages",
                return_value=["ASMA-1234 Fix the thing\n\n--force-release"],
            ),
            mock.patch.object(
                release_gate, "list_added_changesets"
            ) as list_added_changesets_mock,
            mock.patch.object(release_gate, "write_output"),
            mock.patch("sys.stdout", new=output),
        ):
            release_gate.cmd_release_gate(release_gate_args())

        list_added_changesets_mock.assert_not_called()
        self.assertNotIn("::warning", output.getvalue())

    def test_release_gate_degrades_to_no_warning_when_git_diff_fails(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(
                release_gate, "load_commit_messages", return_value=["Update stuff"]
            ),
            mock.patch.object(
                release_gate,
                "run_capture",
                side_effect=RuntimeError("Command failed: git diff"),
            ) as run_capture_mock,
            mock.patch.object(release_gate, "write_output") as write_output_mock,
            mock.patch("sys.stdout", new=output),
        ):
            release_gate.cmd_release_gate(release_gate_args())

        run_capture_mock.assert_called_once()
        self.assertEqual(write_output_mock.call_args_list, NO_RELEASE_OUTPUTS)
        self.assertNotIn("::warning", output.getvalue())

    def test_list_added_changesets_reads_last_commit_without_a_base_tag(
        self,
    ) -> None:
        with mock.patch.object(
            release_gate, "run_capture", return_value=".changeset/new-release.md"
        ) as run_capture_mock:
            without_base = release_gate.list_added_changesets(
                None, release_gate.ANALYSIS_STRATEGY_ALL_COMMITS
            )

        self.assertEqual(without_base, [".changeset/new-release.md"])
        run_capture_mock.assert_called_once_with(
            [
                "git",
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "-r",
                "--diff-filter=A",
                "--root",
                "--diff-merges=first-parent",
                "HEAD",
            ],
            allow_fail=True,
        )

    def test_list_added_changesets_reads_only_the_last_commit(self) -> None:
        with mock.patch.object(
            release_gate,
            "run_capture",
            return_value=".changeset/README.md\n.changeset/a.md",
        ) as run_capture_mock:
            added_changesets = release_gate.list_added_changesets(
                None, release_gate.ANALYSIS_STRATEGY_LAST_COMMIT
            )

        self.assertEqual(added_changesets, [".changeset/a.md"])
        run_capture_mock.assert_called_once_with(
            [
                "git",
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "-r",
                "--diff-filter=A",
                "--root",
                "--diff-merges=first-parent",
                "HEAD",
            ],
            allow_fail=True,
        )

    def test_list_added_changesets_degrades_on_git_errors(self) -> None:
        for strategy in sorted(release_gate.VALID_ANALYSIS_STRATEGIES):
            with (
                self.subTest(strategy=strategy),
                mock.patch.object(
                    release_gate, "run_capture", side_effect=RuntimeError("bad ref")
                ),
            ):
                self.assertEqual(
                    release_gate.list_added_changesets("v1.0.0", strategy), []
                )

    def test_list_added_changesets_requests_added_files_only(self) -> None:
        with mock.patch.object(
            release_gate,
            "run_capture",
            return_value=".changeset/README.md\n.changeset/a.md\n"
            ".changeset/config.json\nsrc/index.ts",
        ) as run_capture_mock:
            added_changesets = release_gate.list_added_changesets(
                "v1.0.0", release_gate.ANALYSIS_STRATEGY_ALL_COMMITS
            )

        self.assertEqual(added_changesets, [".changeset/a.md"])
        run_capture_mock.assert_called_once_with(
            ["git", "diff", "--name-only", "--diff-filter=A", "v1.0.0..HEAD"],
            allow_fail=True,
        )


class ReleaseSkipWarningTests(unittest.TestCase):
    def test_keyed_and_conventional_commits_do_not_warn(self) -> None:
        commits = ["ASMA-1 Fix the thing", "fix: ASMA-2 Fix the other thing"]
        bump_type, should_publish = release_gate.determine_bump_type(commits)

        warning = release_gate.build_release_skip_warning(
            commits, should_publish, "v1.0.0", []
        )

        self.assertEqual(bump_type, "patch")
        self.assertIsNone(warning)

    def test_published_release_never_warns(self) -> None:
        warning = release_gate.build_release_skip_warning(
            ["ASMA-1 Fix the thing"], True, "v1.0.0", [".changeset/a.md"]
        )

        self.assertIsNone(warning)

    def test_no_commits_do_not_warn(self) -> None:
        warning = release_gate.build_release_skip_warning(
            [], False, "v1.0.0", [".changeset/a.md"]
        )

        self.assertIsNone(warning)

    def test_key_in_the_middle_of_the_subject_does_not_warn(self) -> None:
        warning = release_gate.build_release_skip_warning(
            ["Update ASMA-1 notes", "Update stuff\n\nASMA-2 Fix the thing"],
            False,
            "v1.0.0",
            [],
        )

        self.assertIsNone(warning)

    def test_skip_build_marker_does_not_warn(self) -> None:
        warning = release_gate.build_release_skip_warning(
            ["ASMA-1 Fix the thing", "Update stuff\n\n[skip build]"],
            False,
            "v1.0.0",
            [".changeset/a.md"],
        )

        self.assertIsNone(warning)

    def test_warning_lists_five_subjects_and_counts_the_rest(self) -> None:
        commits = [f"ASMA-{number} Change {number}\n\nbody" for number in range(1, 8)]

        warning = release_gate.build_release_skip_warning(commits, False, "v1.0.0", [])

        assert warning is not None
        title, warning = warning
        self.assertEqual(title, "Release gate skipped ticket-keyed commits")
        self.assertIn("since v1.0.0", warning)
        for number in range(1, 6):
            self.assertIn(f"- ASMA-{number} Change {number}", warning)
        self.assertNotIn("ASMA-6 Change 6", warning)
        self.assertIn("- and 2 more", warning)
        self.assertNotIn("body", warning)
        self.assertIn("fix: ASMA-1234 <Summary>", warning)
        self.assertIn("--force-release", warning)

    def test_pending_changesets_alone_warn(self) -> None:
        warning = release_gate.build_release_skip_warning(
            ["Update stuff"], False, "v1.0.0", [".changeset/a.md", ".changeset/b.md"]
        )

        assert warning is not None
        title, warning = warning
        self.assertEqual(
            title, "Release gate skipped a release with pending changesets"
        )
        self.assertIn("Pending changesets: .changeset/a.md, .changeset/b.md", warning)
        self.assertNotIn("Ticket-keyed", warning)

    def test_keyed_commits_with_changesets_use_the_keyed_title(self) -> None:
        warning = release_gate.build_release_skip_warning(
            ["ASMA-1 Fix the thing"], False, "v1.0.0", [".changeset/a.md"]
        )

        assert warning is not None
        title, warning = warning
        self.assertEqual(title, "Release gate skipped ticket-keyed commits")
        self.assertIn("Pending changesets: .changeset/a.md", warning)

    def test_warning_annotation_escapes_workflow_command_values(self) -> None:
        annotation = release_gate.format_warning_annotation(
            "Gate: skipped, 100%", "50% done\r\nnext: line"
        )

        self.assertEqual(
            annotation,
            "::warning title=Gate%3A skipped%2C 100%25::50%25 done%0D%0Anext: line",
        )
        self.assertNotIn("\n", annotation)
        self.assertNotIn("\033", annotation)


# Fixture commits, merges and checkouts run without hooks: `core.hooksPath=` on
# the command line outranks a hooks path from any config file or the environment.
GIT_WITHOUT_HOOKS = ["git", "-c", "core.hooksPath="]


def isolate_git_config(test: unittest.TestCase) -> None:
    """Hide the host's git config from fixture repositories for the rest of `test`.

    Global and system config are ignored, and config injected through the
    environment (`GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_*`,
    `GIT_CONFIG_VALUE_*`) is removed. Repo-local config such as `user.name`
    still applies. `patch.dict` restores the original environment afterwards.
    """
    git_env = mock.patch.dict(
        os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    )
    git_env.start()
    test.addCleanup(git_env.stop)
    for key in list(os.environ):
        if key in {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"} or key.startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        ):
            del os.environ[key]


class ReleaseGateGitRepoTests(unittest.TestCase):
    def setUp(self) -> None:
        isolate_git_config(self)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo_path = Path(self.temp_dir.name)
        self.previous_cwd = Path.cwd()
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo_path, check=True)
        subprocess.run(
            ["git", "config", "user.name", "Test User"], cwd=self.repo_path, check=True
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=self.repo_path,
            check=True,
        )
        (self.repo_path / "README.md").write_text("initial\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "commit", "-m", "chore: Initial commit"],
            cwd=self.repo_path,
            check=True,
        )
        os.chdir(self.repo_path)

    def tearDown(self) -> None:
        os.chdir(self.previous_cwd)
        self.temp_dir.cleanup()

    def commit_files(self, message: str, files: dict[str, str]) -> None:
        for relative_path, content in files.items():
            file_path = self.repo_path / relative_path
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", *files], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "commit", "-m", message],
            cwd=self.repo_path,
            check=True,
        )

    def run_release_gate(
        self, strategy: str = release_gate.ANALYSIS_STRATEGY_ALL_COMMITS
    ) -> tuple[dict[str, str], str]:
        outputs: dict[str, str] = {}
        stdout = StringIO()
        with (
            mock.patch.object(
                release_gate,
                "write_output",
                side_effect=lambda key, value: outputs.__setitem__(key, value),
            ),
            mock.patch("sys.stdout", new=stdout),
        ):
            release_gate.cmd_release_gate(
                release_gate_args(base_ref=None, strategy=strategy)
            )
        return outputs, stdout.getvalue()

    def assert_no_release(self, outputs: dict[str, str]) -> None:
        self.assertEqual(outputs["base_ref"], "v1.0.0")
        self.assertEqual(outputs["should_publish"], "false")
        self.assertEqual(outputs["bump_type"], "none")
        self.assertEqual(outputs["should_continue"], "false")

    def test_release_gate_warns_on_single_keyed_commit(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files("ASMA-1234 Fix the thing", {"src/index.ts": "fix\n"})

        outputs, stdout = self.run_release_gate()

        self.assert_no_release(outputs)
        self.assertIn(
            "::warning title=Release gate skipped ticket-keyed commits::", stdout
        )
        self.assertIn("since v1.0.0", stdout)
        self.assertIn("- ASMA-1234 Fix the thing", stdout)
        self.assertNotIn("Pending changesets", stdout)

    def test_release_gate_keyed_commit_with_force_release_publishes_patch(
        self,
    ) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files(
            "ASMA-1234 Fix the thing\n\n--force-release", {"src/index.ts": "fix\n"}
        )

        outputs, stdout = self.run_release_gate()

        self.assertEqual(outputs["should_publish"], "true")
        self.assertEqual(outputs["bump_type"], "patch")
        self.assertEqual(outputs["should_continue"], "true")
        self.assertNotIn("::warning", stdout)

    def test_release_gate_conventional_keyed_commit_publishes_patch(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files("fix: ASMA-1234 Fix the thing", {"src/index.ts": "fix\n"})

        outputs, stdout = self.run_release_gate()

        self.assertEqual(outputs["should_publish"], "true")
        self.assertEqual(outputs["bump_type"], "patch")
        self.assertEqual(outputs["should_continue"], "true")
        self.assertNotIn("::warning", stdout)

    def test_release_gate_names_changeset_added_by_keyed_commit(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files(
            "ASMA-1234 Fix the thing",
            {".changeset/a.md": "---\n---\n\nFix the thing\n"},
        )

        outputs, stdout = self.run_release_gate()

        self.assert_no_release(outputs)
        self.assertIn(
            "::warning title=Release gate skipped ticket-keyed commits::", stdout
        )
        self.assertIn("Pending changesets: .changeset/a.md", stdout)

    def test_last_commit_only_names_changeset_added_by_the_last_commit(
        self,
    ) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files("Add old changeset", {".changeset/old.md": "old\n"})
        self.commit_files("Update stuff", {".changeset/a.md": "new\n"})

        outputs, stdout = self.run_release_gate(
            release_gate.ANALYSIS_STRATEGY_LAST_COMMIT
        )

        self.assert_no_release(outputs)
        self.assertIn(
            "::warning title=Release gate skipped a release with pending changesets::",
            stdout,
        )
        self.assertIn("Pending changesets: .changeset/a.md%0A", stdout)
        self.assertNotIn("old.md", stdout)

    def test_last_commit_only_names_changeset_brought_in_by_a_merge(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "checkout", "-q", "-b", "x/y"],
            cwd=self.repo_path,
            check=True,
        )
        self.commit_files("Add changeset", {".changeset/a.md": "branch\n"})
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "checkout", "-q", "main"],
            cwd=self.repo_path,
            check=True,
        )
        self.commit_files("Add main changeset", {".changeset/main.md": "main\n"})
        subprocess.run(
            [
                *GIT_WITHOUT_HOOKS,
                "merge",
                "-q",
                "--no-ff",
                "-m",
                "Merge pull request #42 from x/y",
                "x/y",
            ],
            cwd=self.repo_path,
            check=True,
        )

        outputs, stdout = self.run_release_gate(
            release_gate.ANALYSIS_STRATEGY_LAST_COMMIT
        )

        self.assert_no_release(outputs)
        self.assertIn(
            "::warning title=Release gate skipped a release with pending changesets::",
            stdout,
        )
        self.assertIn("Pending changesets: .changeset/a.md%0A", stdout)
        self.assertNotIn("main.md", stdout)

    def test_last_commit_only_names_changeset_added_by_a_root_commit(self) -> None:
        solo_path = self.repo_path / "solo"
        for command in (
            ["git", "init", "-q", "-b", "main", str(solo_path)],
            ["git", "-C", str(solo_path), "config", "user.name", "Test User"],
            ["git", "-C", str(solo_path), "config", "user.email", "test@example.com"],
        ):
            subprocess.run(command, check=True)
        os.chdir(solo_path)
        self.repo_path = solo_path
        self.commit_files("Add changeset", {".changeset/a.md": "first\n"})

        outputs, stdout = self.run_release_gate(
            release_gate.ANALYSIS_STRATEGY_LAST_COMMIT
        )

        self.assertEqual(outputs["base_ref"], "")
        self.assertEqual(outputs["should_publish"], "false")
        self.assertEqual(outputs["should_continue"], "false")
        self.assertIn(
            "::warning title=Release gate skipped a release with pending changesets::",
            stdout,
        )
        self.assertIn("Pending changesets: .changeset/a.md%0A", stdout)

    def test_release_gate_ignores_changesets_added_before_the_tag(self) -> None:
        self.commit_files(
            "chore: Add changesets",
            {".changeset/a.md": "first\n", ".changeset/README.md": "first\n"},
        )
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files(
            "Update stuff",
            {".changeset/a.md": "second\n", ".changeset/README.md": "second\n"},
        )

        outputs, stdout = self.run_release_gate()

        self.assert_no_release(outputs)
        self.assertNotIn("::warning", stdout)

    def use_fresh_repo(self) -> None:
        """Switch to an empty repository without tags or commits."""
        fresh_path = self.repo_path / "fresh"
        for command in (
            ["git", "init", "-q", "-b", "main", str(fresh_path)],
            ["git", "-C", str(fresh_path), "config", "user.name", "Test User"],
            ["git", "-C", str(fresh_path), "config", "user.email", "test@example.com"],
        ):
            subprocess.run(command, check=True)
        os.chdir(fresh_path)
        self.repo_path = fresh_path

    def test_release_gate_names_first_release_changeset_without_a_tag(self) -> None:
        self.use_fresh_repo()
        self.commit_files(
            "Add release notes",
            {".changeset/new-release.md": "first\n", "README.md": "readme\n"},
        )

        outputs, stdout = self.run_release_gate()

        self.assertEqual(outputs["base_ref"], "")
        self.assertEqual(outputs["should_publish"], "false")
        self.assertEqual(outputs["bump_type"], "none")
        self.assertEqual(outputs["should_continue"], "false")
        self.assertIn(
            "::warning title=Release gate skipped a release with pending changesets::",
            stdout,
        )
        self.assertIn("Pending changesets: .changeset/new-release.md%0A", stdout)

    def test_release_gate_ignores_historical_changesets_without_a_tag(self) -> None:
        self.use_fresh_repo()
        self.commit_files("Add release notes", {".changeset/old.md": "old\n"})
        self.commit_files("Update stuff", {"src/index.ts": "x\n"})

        outputs, stdout = self.run_release_gate()

        self.assertEqual(outputs["base_ref"], "")
        self.assertEqual(outputs["should_publish"], "false")
        self.assertEqual(outputs["should_continue"], "false")
        self.assertNotIn("::warning", stdout)

    def test_release_gate_ignores_added_changeset_readme(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        self.commit_files("Update stuff", {".changeset/README.md": "readme\n"})

        outputs, stdout = self.run_release_gate()

        self.assert_no_release(outputs)
        self.assertNotIn("::warning", stdout)

    def test_list_added_changesets_returns_empty_for_unknown_base(self) -> None:
        added_changesets = release_gate.list_added_changesets(
            "v9.9.9", release_gate.ANALYSIS_STRATEGY_ALL_COMMITS
        )

        self.assertEqual(added_changesets, [])

    def test_list_changed_files_uses_base_ref(self) -> None:
        subprocess.run(["git", "tag", "v1.0.0"], cwd=self.repo_path, check=True)
        src_dir = self.repo_path / "src"
        src_dir.mkdir()
        (src_dir / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/index.ts"], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "commit", "-m", "feat: Add source"],
            cwd=self.repo_path,
            check=True,
        )

        changed_files = release_gate.list_changed_files("v1.0.0")

        self.assertEqual(changed_files, ["src/index.ts"])

    def test_list_changed_files_without_tag_returns_tracked_files(self) -> None:
        src_dir = self.repo_path / "src"
        src_dir.mkdir()
        (src_dir / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/index.ts"], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "commit", "-m", "feat: Add source"],
            cwd=self.repo_path,
            check=True,
        )

        changed_files = release_gate.list_changed_files(None)

        self.assertEqual(changed_files, ["README.md", "src/index.ts"])

    def test_load_commit_messages_without_tag_reads_full_history(self) -> None:
        src_dir = self.repo_path / "src"
        src_dir.mkdir()
        (src_dir / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/index.ts"], cwd=self.repo_path, check=True)
        subprocess.run(
            [*GIT_WITHOUT_HOOKS, "commit", "-m", "feat: Add source"],
            cwd=self.repo_path,
            check=True,
        )

        commits = release_gate.load_commit_messages(
            release_gate.ANALYSIS_STRATEGY_ALL_COMMITS,
            None,
        )

        self.assertEqual(commits, ["feat: Add source", "chore: Initial commit"])


if __name__ == "__main__":
    unittest.main()
