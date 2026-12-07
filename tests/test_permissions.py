import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from relaygent import permissions
from relaygent.config import Settings, Trusted


def settings(home: Path, workspace: Path, *, trusted: Trusted | None = None,
             auto_approve: bool = True) -> Settings:
    return Settings(
        home=home,
        models={"fake/model": ("python",)},
        default_model="fake/model",
        default_workspace=workspace,
        default_timeout_seconds=30,
        max_concurrent=4,
        auto_approve=auto_approve,
        trusted=trusted,
    )


def runtime_effect(rules, action: str, resource: str) -> str:
    """Evaluate rules the way OpenCode does: last matching rule wins."""

    effect = "ask"
    for rule in rules:
        if (permissions._wildcard_match(action, rule["action"])
                and permissions._wildcard_match(resource, rule["resource"])):
            effect = rule["effect"]
    return effect


class PermissionPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / "home"
        self.workspace = self.base / "work"
        self.home.mkdir()
        self.workspace.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_default_plan_reads_and_writes_workspace(self):
        plan = permissions.plan(settings(self.home, self.workspace), self.workspace)
        self.assertEqual(plan.read_paths, (self.workspace,))
        self.assertEqual(plan.write_paths, (self.workspace,))
        self.assertEqual(plan.shell_allowlist, ())
        self.assertTrue(plan.auto_approve)
        self.assertEqual(plan.rules[0], {"action": "*", "resource": "*", "effect": "deny"})
        self.assertEqual(runtime_effect(plan.rules, "read", "hello.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "edit", "hello.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "read", "../outside.txt"), "deny")
        self.assertEqual(runtime_effect(plan.rules, "shell", "cat hello.txt"), "deny")
        self.assertEqual(runtime_effect(plan.rules, "todowrite", "*"), "allow")

    def test_write_paths_imply_reads(self):
        output = self.workspace / "output"
        output.mkdir()
        plan = permissions.plan(
            settings(self.home, self.workspace), self.workspace,
            read_paths=[], write_paths=[str(output)],
        )
        self.assertEqual(plan.read_paths, (output,))
        self.assertEqual(plan.write_paths, (output,))
        self.assertEqual(runtime_effect(plan.rules, "read", "output/a.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "edit", "output/a.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "read", "other/a.txt"), "deny")

    def test_sibling_read_grant_is_relative_and_scoped(self):
        sibling = self.base / "sibling"
        sibling.mkdir()
        trusted = Trusted(
            project_roots=(self.base,),
            read_roots=(self.base,),
            write_roots=(self.base,),
            protected_paths=(self.home,),
        )
        plan = permissions.plan(
            settings(self.home, self.workspace, trusted=trusted), self.workspace,
            read_paths=[str(sibling)], write_paths=[],
        )
        self.assertEqual(runtime_effect(plan.rules, "read", "../sibling/a.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "read", "../other/a.txt"), "deny")
        self.assertEqual(runtime_effect(plan.rules, "edit", "../sibling/a.txt"), "deny")

    def test_rejects_path_outside_trusted_roots(self):
        outside = self.base / "outside"
        outside.mkdir()
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace), self.workspace,
                read_paths=[str(outside)],
            )

    def test_rejects_protected_path_and_workspace_overlap(self):
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace), self.workspace,
                read_paths=[str(self.home)],
            )
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(settings(self.home, self.home), self.home)

    def test_rejects_ancestor_grant(self):
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace), self.workspace,
                read_paths=[str(self.base)],
            )

    def test_rejects_workspace_outside_project_roots(self):
        other = self.base / "other"
        other.mkdir()
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(settings(self.home, self.workspace), other)

    def test_shell_requires_trusted_allowlist(self):
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace), self.workspace,
                shell_allowlist=["cat"],
            )
        trusted = Trusted(
            project_roots=(self.workspace,),
            read_roots=(self.workspace,),
            write_roots=(self.workspace,),
            protected_paths=(self.home,),
            shell_allowlist=("cat *",),
        )
        plan = permissions.plan(
            settings(self.home, self.workspace, trusted=trusted), self.workspace,
            shell_allowlist=["cat"],
        )
        self.assertEqual(plan.shell_allowlist, ("cat", "cat *"))
        self.assertEqual(runtime_effect(plan.rules, "shell", "cat hello.txt"), "allow")
        self.assertEqual(runtime_effect(plan.rules, "shell", "rm hello.txt"), "deny")
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace, trusted=trusted), self.workspace,
                shell_allowlist=["rm *"],
            )
        with self.assertRaises(permissions.PermissionError):
            permissions.plan(
                settings(self.home, self.workspace, trusted=trusted), self.workspace,
                shell_allowlist=["*"],
            )

    def test_glob_and_grep_denied_for_partial_read_scope(self):
        inner = self.workspace / "inner"
        inner.mkdir()
        plan = permissions.plan(
            settings(self.home, self.workspace), self.workspace,
            read_paths=[str(inner)], write_paths=[],
        )
        self.assertEqual(runtime_effect(plan.rules, "glob", "*.py"), "deny")
        self.assertEqual(runtime_effect(plan.rules, "grep", "secret"), "deny")
        whole = permissions.plan(settings(self.home, self.workspace), self.workspace)
        self.assertEqual(runtime_effect(whole.rules, "glob", "*.py"), "allow")
        self.assertEqual(runtime_effect(whole.rules, "grep", "secret"), "allow")
        self.assertEqual(runtime_effect(whole.rules, "glob", "../*"), "deny")

    def test_hard_restrictions_win_over_broad_allows(self):
        plan = permissions.plan(settings(self.home, self.workspace), self.workspace)
        self.assertEqual(
            runtime_effect(plan.rules, "read", str(self.home / "secret.txt")), "deny"
        )
        self.assertEqual(
            runtime_effect(plan.rules, "edit", str(self.home / "secret.txt")), "deny"
        )
        self.assertEqual(
            runtime_effect(plan.rules, "read", "../home/secret.txt"), "deny"
        )
        self.assertEqual(
            runtime_effect(plan.rules, "external_directory", str(self.home / "x")),
            "deny",
        )

    def test_auto_approve_is_per_plan(self):
        default = permissions.plan(settings(self.home, self.workspace), self.workspace)
        self.assertTrue(default.auto_approve)
        disabled = permissions.plan(
            settings(self.home, self.workspace), self.workspace, auto_approve=False
        )
        self.assertFalse(disabled.auto_approve)


class WorkerConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / "home"
        self.workspace = self.base / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.settings = settings(self.home, self.workspace)
        self.plan = permissions.plan(self.settings, self.workspace)

    def tearDown(self):
        self.temp.cleanup()

    def test_generated_config_is_isolated_and_private(self):
        with mock.patch.object(permissions, "provider_config", return_value={}):
            directory = permissions.write_worker_config(self.settings, "job123", self.plan)
        document = json.loads((directory / "opencode.json").read_text())
        self.assertEqual(document["mcp"], {"servers": {}})
        self.assertEqual(
            document["permissions"][0],
            {"action": "*", "resource": "*", "effect": "deny"},
        )
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE((directory / "opencode.json").stat().st_mode), 0o600
        )
        # The worker cannot edit the config directory it is using.
        self.assertEqual(
            runtime_effect(
                document["permissions"], "edit", str(directory / "opencode.json")
            ),
            "deny",
        )

    def test_worker_env_replaces_and_clears_config_variables(self):
        directory = self.base / "worker-config"
        directory.mkdir()
        with mock.patch.dict(os.environ, {
            "OPENCODE_CONFIG": "/tmp/global.json",
            "OPENCODE_CONFIG_CONTENT": "{}",
        }, clear=False):
            env = permissions.worker_env(directory)
        self.assertEqual(env["OPENCODE_CONFIG_DIR"], str(directory))
        self.assertEqual(env["OPENCODE_CONFIG_PROJECT_DISABLE"], "1")
        self.assertNotIn("OPENCODE_CONFIG", env)
        self.assertNotIn("OPENCODE_CONFIG_CONTENT", env)

    def test_only_provider_definitions_are_copied(self):
        config = self.base / "opencode.jsonc"
        config.write_text("""{
            // providers are copied
            "providers": {"rain": {"name": "RAIN"}},
            "mcp": {"servers": {"relaygent": {"type": "local"}}},
            "agents": {"build": {"permissions": []}},
            "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        }""")
        with mock.patch.object(
            permissions, "opencode_config_files", return_value=[config]
        ):
            copied = permissions.provider_config()
        self.assertEqual(copied, {"providers": {"rain": {"name": "RAIN"}}})


class PermissionChangesTests(unittest.TestCase):
    def test_changes_only_include_differences(self):
        before = {
            "read_paths": ["/a"], "write_paths": ["/a"],
            "shell_allowlist": [], "auto_approve": True,
        }
        after = dict(before, write_paths=["/b"])
        changes = permissions.permission_changes("parent", before, after)
        self.assertEqual(changes["parent"], "parent")
        self.assertEqual(
            changes["changes"],
            {"write_paths": {"from": ["/a"], "to": ["/b"]}},
        )


if __name__ == "__main__":
    unittest.main()
