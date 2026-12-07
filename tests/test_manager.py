import asyncio
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

from relaygent.config import Settings, Trusted
from relaygent.manager import Manager, ManagerError
from relaygent.store import Store


FAKE = str(Path(__file__).with_name("fake_opencode.py"))


def settings(home: Path, workspace: Path, *, max_concurrent: int = 4,
             timeout: int = 30, auto_approve: bool = True,
             trusted: Trusted | None = None) -> Settings:
    return Settings(
        home=home,
        models={"fake/model": (sys.executable, FAKE)},
        default_model="fake/model",
        default_workspace=workspace,
        default_timeout_seconds=timeout,
        max_concurrent=max_concurrent,
        auto_approve=auto_approve,
        trusted=trusted,
    )


def trusted_for(root: Path, *, protected: tuple[Path, ...] = (),
                shell_allowlist: tuple[str, ...] = ()) -> Trusted:
    return Trusted(
        project_roots=(root.resolve(),),
        read_roots=(root.resolve(),),
        write_roots=(root.resolve(),),
        protected_paths=tuple(path.resolve() for path in protected),
        shell_allowlist=shell_allowlist,
    )


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name) / "home"
        self.workspace = Path(self.temp.name) / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.manager = Manager(settings(self.home, self.workspace))

    async def asyncTearDown(self):
        await self.manager.shutdown()
        self.temp.cleanup()

    async def test_success(self):
        job = await self.manager.spawn(prompt="do things", label="alpha")
        self.assertEqual(job["status"], "queued")
        result = await self.manager.wait([job["id"]], 20)
        self.assertFalse(result["timed_out"])
        final = self.manager.snapshot(job["id"], events=20, output_chars=10_000)
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual(final["output"], "Hello world")
        self.assertEqual(final["session_id"], "ses_fake_0001")
        self.assertEqual(final["usage"]["cost"], 0.001)
        kinds = [event["kind"] for event in final["events"]]
        self.assertIn("tool", kinds)
        self.assertIn("step_finish", kinds)

    async def test_failure(self):
        job = await self.manager.spawn(prompt="please FAIL")
        await self.manager.wait([job["id"]], 20)
        final = self.manager.snapshot(job["id"], output_chars=1000)
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["exit_code"], 7)
        self.assertIn("synthetic provider failure", final["error"])

    async def test_cancel(self):
        job = await self.manager.spawn(prompt="SLOW")
        await asyncio.sleep(0.3)
        self.assertEqual(self.manager.snapshot(job["id"])["status"], "running")
        await self.manager.cancel(job["id"])
        result = await self.manager.wait([job["id"]], 10)
        self.assertFalse(result["timed_out"])
        final = self.manager.snapshot(job["id"])
        self.assertEqual(final["status"], "cancelled")

    async def test_timeout(self):
        manager = Manager(settings(self.home / "second", self.workspace, timeout=1))
        try:
            job = await manager.spawn(prompt="SLOW")
            result = await manager.wait([job["id"]], 10)
            self.assertFalse(result["timed_out"])
            self.assertEqual(manager.snapshot(job["id"])["status"], "timed_out")
        finally:
            await manager.shutdown()

    async def test_concurrency_limit(self):
        manager = Manager(settings(self.home / "second", self.workspace, max_concurrent=1))
        try:
            await manager.spawn(prompt="SLOW")
            with self.assertRaises(ManagerError):
                await manager.spawn(prompt="second")
        finally:
            await manager.shutdown()

    async def test_continue_reuses_session(self):
        job = await self.manager.spawn(prompt="first")
        await self.manager.wait([job["id"]], 20)
        follow = await self.manager.continue_job(job["id"], "second")
        await self.manager.wait([follow["id"]], 20)
        final = self.manager.snapshot(follow["id"], output_chars=1000)
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual(final["session_id"], "ses_fake_0001")
        self.assertEqual(final["continued_from"], job["id"])

    async def test_unknown_model_and_workspace(self):
        with self.assertRaises(ManagerError):
            await self.manager.spawn(prompt="x", model="nope/model")
        with self.assertRaises(ManagerError):
            await self.manager.spawn(prompt="x", workspace=str(self.workspace / "missing"))
        with self.assertRaises(ManagerError):
            await self.manager.spawn(prompt="   ")

    async def test_shutdown_cancels_running(self):
        job = await self.manager.spawn(prompt="SLOW")
        await asyncio.sleep(0.3)
        await self.manager.shutdown()
        store = Store(settings(self.home, self.workspace))
        try:
            final = store.get(job["id"])
        finally:
            store.close()
        self.assertEqual(final["status"], "cancelled")

    def test_launcher_auto_approves_by_default(self):
        argv = self.manager._argv("fake/model", None, True)
        self.assertIn("--auto", argv)
        self.assertEqual(self.manager.settings.auto_approve, True)
        self.assertNotIn("--auto", self.manager._argv("fake/model", None, False))

    def test_second_server_is_rejected(self):
        with self.assertRaises(ManagerError):
            Manager(settings(self.home, self.workspace))

    def test_orphans_are_interrupted(self):
        home = self.home / "orphan-home"
        store = Store(settings(home, self.workspace))
        job_id = store.create(label="x", prompt="x", model="fake/model",
                              workspace=str(self.workspace), timeout_seconds=5)
        store.started(job_id)
        store.close()
        manager = Manager(settings(home, self.workspace))
        try:
            self.assertEqual(manager.interrupted, 1)
            self.assertEqual(manager.snapshot(job_id)["status"], "interrupted")
        finally:
            # shutdown is async; close the store directly for this sync test
            manager.store.close()

    # ---------------------------------------------------------- permissions

    async def test_spawn_records_effective_permissions(self):
        job = await self.manager.spawn(prompt="hello")
        await self.manager.wait([job["id"]], 20)
        final = self.manager.snapshot(job["id"], output_chars=1000)
        permissions = final["permissions"]
        self.assertEqual(permissions["workspace"], str(self.workspace.resolve()))
        self.assertEqual(permissions["read_paths"], [str(self.workspace.resolve())])
        self.assertEqual(permissions["write_paths"], [str(self.workspace.resolve())])
        self.assertEqual(permissions["shell_allowlist"], [])
        self.assertTrue(permissions["auto_approve"])
        self.assertEqual(permissions["rules"][0],
                         {"action": "*", "resource": "*", "effect": "deny"})

        config_path = Path(permissions["config_path"])
        self.assertTrue(config_path.is_file())
        self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
        document = json.loads(config_path.read_text())
        self.assertEqual(document["permissions"][0],
                         {"action": "*", "resource": "*", "effect": "deny"})
        self.assertIn("permissions", document)
        # The worker's own config directory is hard-protected.
        home = str(self.home.resolve())
        self.assertTrue(any(
            rule["action"] == "edit" and rule["effect"] == "deny"
            and rule["resource"] == home
            for rule in permissions["rules"]
        ))

    async def test_granted_read_and_write_paths(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        data = root / "data"
        workspace.mkdir(parents=True)
        data.mkdir()
        manager = Manager(settings(
            self.home / "grant-home", workspace,
            trusted=trusted_for(root),
        ))
        try:
            job = await manager.spawn(
                prompt="hello", read_paths=[str(data)], write_paths=[],
            )
            permissions = manager.snapshot(job["id"])["permissions"]
            self.assertEqual(permissions["read_paths"], [str(data.resolve())])
            self.assertEqual(permissions["write_paths"], [])
            self.assertTrue(any(
                rule == {"action": "read", "resource": str(data.resolve()) + "/*",
                         "effect": "allow"}
                for rule in permissions["rules"]
            ))
            self.assertFalse(any(
                rule["action"] == "edit" and rule["resource"].startswith(str(data.resolve()))
                for rule in permissions["rules"]
            ))
        finally:
            await manager.shutdown()

    async def test_write_paths_imply_read(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        out = root / "out"
        workspace.mkdir(parents=True)
        out.mkdir()
        manager = Manager(settings(
            self.home / "write-home", workspace,
            trusted=trusted_for(root),
        ))
        try:
            job = await manager.spawn(
                prompt="hello", read_paths=[], write_paths=[str(out)],
            )
            permissions = manager.snapshot(job["id"])["permissions"]
            self.assertIn(str(out.resolve()), permissions["read_paths"])
            self.assertIn(str(out.resolve()), permissions["write_paths"])
        finally:
            await manager.shutdown()

    async def test_path_outside_trusted_root_is_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        with self.assertRaises(ManagerError) as caught:
            await self.manager.spawn(prompt="hello", read_paths=[str(outside)])
        self.assertIn("trusted", str(caught.exception).lower())

    async def test_protected_path_cannot_be_granted(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        secret = root / "secret"
        workspace.mkdir(parents=True)
        secret.mkdir()
        manager = Manager(settings(
            self.home / "protected-home", workspace,
            trusted=trusted_for(root, protected=(secret,)),
        ))
        try:
            with self.assertRaises(ManagerError) as caught:
                await manager.spawn(prompt="hello", read_paths=[str(secret)])
            self.assertIn("protected", str(caught.exception).lower())
        finally:
            await manager.shutdown()

    async def test_workspace_ancestor_path_is_rejected(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        workspace.mkdir(parents=True)
        manager = Manager(settings(
            self.home / "ancestor-home", workspace,
            trusted=trusted_for(root),
        ))
        try:
            with self.assertRaises(ManagerError):
                await manager.spawn(prompt="hello", read_paths=[str(root)])
        finally:
            await manager.shutdown()

    async def test_shell_requires_trusted_allowlist(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        workspace.mkdir(parents=True)
        denied = Manager(settings(
            self.home / "shell-deny", workspace,
            trusted=trusted_for(root),
        ))
        try:
            with self.assertRaises(ManagerError) as caught:
                await denied.spawn(prompt="hello", shell_allowlist=["cat"])
            self.assertIn("shell", str(caught.exception).lower())
        finally:
            await denied.shutdown()

        allowed = Manager(settings(
            self.home / "shell-allow", workspace,
            trusted=trusted_for(root, shell_allowlist=("cat *",)),
        ))
        try:
            job = await allowed.spawn(prompt="hello", shell_allowlist=["cat"])
            permissions = allowed.snapshot(job["id"])["permissions"]
            self.assertIn("cat", permissions["shell_allowlist"])
            self.assertIn("cat *", permissions["shell_allowlist"])
            self.assertTrue(any(
                rule["action"] == "shell" and rule["effect"] == "allow"
                for rule in permissions["rules"]
            ))
        finally:
            await allowed.shutdown()

    async def test_continue_preserves_permissions(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        data = root / "data"
        workspace.mkdir(parents=True)
        data.mkdir()
        manager = Manager(settings(
            self.home / "continue-home", workspace,
            trusted=trusted_for(root),
        ))
        try:
            job = await manager.spawn(
                prompt="first", read_paths=[str(data)], write_paths=[],
            )
            await manager.wait([job["id"]], 20)
            parent = manager.snapshot(job["id"])["permissions"]
            follow = await manager.continue_job(job["id"], "second")
            child = manager.snapshot(follow["id"])
            self.assertEqual(child["permissions"]["read_paths"], parent["read_paths"])
            self.assertEqual(child["permissions"]["write_paths"], [])
            self.assertEqual(child["permission_changes"]["changes"], {})
        finally:
            await manager.shutdown()

    async def test_continue_records_revised_permissions(self):
        root = Path(self.temp.name) / "root"
        workspace = root / "work"
        data = root / "data"
        workspace.mkdir(parents=True)
        data.mkdir()
        manager = Manager(settings(
            self.home / "revise-home", workspace,
            trusted=trusted_for(root),
        ))
        try:
            job = await manager.spawn(prompt="first")
            await manager.wait([job["id"]], 20)
            follow = await manager.continue_job(
                job["id"], "second", read_paths=[str(data)], write_paths=[],
            )
            child = manager.snapshot(follow["id"])
            self.assertEqual(child["permissions"]["read_paths"], [str(data.resolve())])
            self.assertEqual(child["permissions"]["write_paths"], [])
            changes = child["permission_changes"]
            self.assertEqual(changes["parent"], job["id"])
            self.assertIn("read_paths", changes["changes"])
            self.assertIn("write_paths", changes["changes"])
        finally:
            await manager.shutdown()

    async def test_continue_cannot_escape_trusted_boundary(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        job = await self.manager.spawn(prompt="first")
        await self.manager.wait([job["id"]], 20)
        with self.assertRaises(ManagerError):
            await self.manager.continue_job(
                job["id"], "second", read_paths=[str(outside)],
            )


if __name__ == "__main__":
    unittest.main()
