import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest

from relaygent.config import Settings
from relaygent.manager import Manager, ManagerError
from relaygent.store import Store


FAKE = str(Path(__file__).with_name("fake_opencode.py"))


def settings(home: Path, workspace: Path, *, max_concurrent: int = 4,
             timeout: int = 30) -> Settings:
    return Settings(
        home=home,
        models={"fake/model": (sys.executable, FAKE)},
        default_model="fake/model",
        default_workspace=workspace,
        default_timeout_seconds=timeout,
        max_concurrent=max_concurrent,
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


if __name__ == "__main__":
    unittest.main()
