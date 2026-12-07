"""Job lifecycle: launch one OpenCode process per subagent, capture its events.

There is intentionally no separate daemon or IPC layer. The MCP server is the
single owner of the children it starts. A clean shutdown stops them; an
unclean shutdown is reconciled on the next start by marking the jobs
interrupted. Jobs are never automatically re-run.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
from pathlib import Path
import os
import signal
import shutil
import time
from typing import Any

from . import opencode
from . import permissions
from .config import Settings
from .store import Store, TERMINAL, new_id


class ManagerError(RuntimeError):
    pass


LOG_BYTES = 10 * 1024 * 1024
STDERR_BYTES = 2 * 1024 * 1024


class Manager:
    def __init__(self, settings: Settings, store: Store | None = None):
        self.settings = settings
        settings.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = open(settings.home / "relaygent.lock", "a+")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            raise ManagerError(
                f"another Relaygent server is already using {settings.home}"
            ) from None
        self.store = store or Store(settings)
        self.interrupted = self.store.mark_orphans()
        self.tasks: dict[str, asyncio.Task] = {}
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.cancelling: set[str] = set()
        self.shutting_down = False
        settings.logs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    # ------------------------------------------------------------------ spawn

    def _validate(self, model: str, workspace: str | None, prompt: str,
                  *, read_paths: list[str] | None,
                  write_paths: list[str] | None,
                  auto_approve: bool | None,
                  shell_allowlist: list[str] | None) -> tuple[str, Path, permissions.PermissionPlan]:
        if model not in self.settings.models:
            allowed = ", ".join(sorted(self.settings.models))
            raise ManagerError(f"unknown model {model!r}; configured models: {allowed}")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ManagerError("prompt must be non-empty text")
        if len(prompt) > self.settings.max_prompt_chars:
            raise ManagerError(f"prompt exceeds {self.settings.max_prompt_chars} characters")
        path = Path(workspace or self.settings.default_workspace).expanduser()
        try:
            path = path.resolve(strict=True)
        except OSError:
            raise ManagerError(f"workspace does not exist: {path}") from None
        if not path.is_dir():
            raise ManagerError(f"workspace is not a directory: {path}")
        try:
            plan = permissions.plan(
                self.settings, path,
                read_paths=read_paths, write_paths=write_paths,
                auto_approve=auto_approve, shell_allowlist=shell_allowlist,
            )
        except permissions.PermissionError as error:
            raise ManagerError(str(error)) from None
        except OSError as error:
            raise ManagerError(f"cannot prepare worker permissions: {error}") from None
        return str(path), path, plan

    def _argv(self, model: str, session_id: str | None, auto_approve: bool) -> list[str]:
        argv = list(self.settings.models[model])
        executable = argv[0]
        resolved = shutil.which(executable) if not os.path.isabs(executable) else executable
        if not resolved or not os.access(resolved, os.X_OK):
            raise ManagerError(f"launcher is not executable: {executable}")
        argv[0] = resolved
        if "--standalone" not in argv and Path(resolved).name == "opencode":
            argv.append("--standalone")
        argv += ["run", "--format", "json", "--model", model]
        if auto_approve:
            argv.append("--auto")
        if session_id:
            argv += ["--session", session_id]
        return argv

    async def spawn(self, *, prompt: str, model: str | None = None,
                    label: str | None = None, workspace: str | None = None,
                    timeout_seconds: int | None = None,
                    session_id: str | None = None,
                    continued_from: str | None = None,
                    read_paths: list[str] | None = None,
                    write_paths: list[str] | None = None,
                    auto_approve: bool | None = None,
                    shell_allowlist: list[str] | None = None,
                    _parent_permissions: dict | None = None) -> dict[str, Any]:
        if self.shutting_down:
            raise ManagerError("server is shutting down")
        model = model or self.settings.default_model
        workspace_path, path, plan = self._validate(
            model, workspace, prompt,
            read_paths=read_paths, write_paths=write_paths,
            auto_approve=auto_approve, shell_allowlist=shell_allowlist,
        )
        if len(self.tasks) >= self.settings.max_concurrent:
            raise ManagerError(
                f"concurrency limit reached ({self.settings.max_concurrent}); "
                "wait for or cancel a running agent first"
            )
        timeout = self.settings.default_timeout_seconds if timeout_seconds is None else timeout_seconds
        if type(timeout) is not int or not 1 <= timeout <= 86_400:
            raise ManagerError("timeout_seconds must be an integer between 1 and 86400")
        argv = self._argv(model, session_id, plan.auto_approve)

        label = (label or "agent").strip() or "agent"
        job_id = new_id()
        try:
            config_dir = permissions.write_worker_config(self.settings, job_id, plan)
        except (OSError, permissions.PermissionError) as error:
            raise ManagerError(f"cannot write worker permission config: {error}") from None
        history = plan.history(config_dir)
        changes = (
            permissions.permission_changes(continued_from, _parent_permissions, history)
            if continued_from is not None else None
        )
        self.store.create(
            job_id=job_id, label=label[:120], prompt=prompt, model=model,
            workspace=workspace_path, timeout_seconds=timeout,
            continued_from=continued_from, session_id=session_id,
            permissions=history, permission_changes=changes,
        )
        task = asyncio.create_task(
            self._run(
                job_id, argv, permissions.prompt_with_policy(prompt, plan),
                path, timeout, permissions.worker_env(config_dir),
            )
        )
        self.tasks[job_id] = task
        task.add_done_callback(lambda done, jid=job_id: self.tasks.pop(jid, None))
        return self.snapshot(job_id)

    async def continue_job(self, job_id: str, prompt: str,
                           timeout_seconds: int | None = None,
                           read_paths: list[str] | None = None,
                           write_paths: list[str] | None = None,
                           auto_approve: bool | None = None,
                           shell_allowlist: list[str] | None = None) -> dict[str, Any]:
        job = self.store.get(job_id)
        if not job:
            raise ManagerError(f"unknown agent: {job_id}")
        if job["status"] not in TERMINAL:
            raise ManagerError("agent is still running; wait for it to finish before continuing it")
        if not job["session_id"]:
            raise ManagerError("agent has no provider session ID and cannot be continued")
        if self.store.session_busy(job["session_id"]):
            raise ManagerError("this agent session already has an active run")

        parent_permissions = None
        if job["permissions"]:
            try:
                parent_permissions = json.loads(job["permissions"])
            except ValueError:
                parent_permissions = None
        if parent_permissions:
            # Omitted values preserve the parent's effective permissions; the
            # coordinator may still request a narrower or wider plan, which is
            # re-validated against the trusted boundaries.
            if read_paths is None:
                read_paths = parent_permissions.get("read_paths")
            if write_paths is None:
                write_paths = parent_permissions.get("write_paths")
            if auto_approve is None:
                auto_approve = parent_permissions.get("auto_approve")
            if shell_allowlist is None:
                shell_allowlist = parent_permissions.get("shell_allowlist")

        return await self.spawn(
            prompt=prompt, model=job["model"], label=job["label"],
            workspace=job["workspace"], timeout_seconds=timeout_seconds,
            session_id=job["session_id"], continued_from=job_id,
            read_paths=read_paths, write_paths=write_paths,
            auto_approve=auto_approve, shell_allowlist=shell_allowlist,
            _parent_permissions=parent_permissions,
        )

    # ------------------------------------------------------------------- run

    async def _run(self, job_id: str, argv: list[str], prompt: str, cwd: Path,
                   timeout: int, env: dict[str, str] | None = None) -> None:
        log_path = self.settings.logs_dir / f"{job_id}.jsonl"
        err_path = self.settings.logs_dir / f"{job_id}.stderr"
        stderr_tail = bytearray()
        output: list[str] = []
        output_size = 0
        last_error: str | None = None
        usage: dict | None = None
        counters = {"parse_errors": 0}
        timed_out = False

        proc: asyncio.subprocess.Process | None = None
        stdout_task = stderr_task = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(cwd), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True, limit=opencode.MAX_LINE, env=env,
            )
            self.procs[job_id] = proc
            self.store.started(job_id)
            assert proc.stdin is not None
            proc.stdin.write(prompt.encode("utf-8", "replace"))
            await proc.stdin.drain()
            proc.stdin.close()

            def on_text(text: str) -> None:
                nonlocal output_size
                if output_size >= self.settings.max_output_chars:
                    return
                kept = text[: self.settings.max_output_chars - output_size]
                output.append(kept)
                output_size += len(kept)

            def on_event(kind: str, text: str | None, data: dict | None) -> None:
                nonlocal last_error, usage
                if kind == "text":
                    on_text(text or "")
                    return
                if kind == "error":
                    last_error = text
                if kind == "step_finish":
                    usage = opencode.usage_from(data) or usage
                self.store.append_event(job_id, kind, text, data, self.settings.max_events)

            stdout_task = asyncio.create_task(
                self._read_stdout(
                    proc, log_path, on_event,
                    lambda sid: self.store.session(job_id, sid), counters,
                ),
            )
            stderr_task = asyncio.create_task(
                self._read_stderr(proc, err_path, stderr_tail),
            )

            wait_task = asyncio.ensure_future(proc.wait())
            try:
                code = await asyncio.wait_for(asyncio.shield(wait_task), timeout)
            except asyncio.TimeoutError:
                timed_out = True
                await self._signal(proc, signal.SIGTERM)
                try:
                    code = await asyncio.wait_for(wait_task, 3)
                except asyncio.TimeoutError:
                    await self._signal(proc, signal.SIGKILL)
                    code = await wait_task

            await self._finish_readers(stdout_task, stderr_task)
        except asyncio.CancelledError:
            if proc is not None:
                await self._signal(proc, signal.SIGKILL)
            try:
                self.store.finish(job_id, "cancelled", error="cancelled by server shutdown")
            except Exception:
                pass
            raise
        except Exception as error:  # launch failure or storage failure
            if proc is not None:
                await self._signal(proc, signal.SIGKILL)
            self.store.finish(job_id, "failed", error=f"{type(error).__name__}: {error}")
            return
        finally:
            self.procs.pop(job_id, None)
            was_cancelled = job_id in self.cancelling
            self.cancelling.discard(job_id)

        parse_errors = counters["parse_errors"]
        if timed_out:
            status = "timed_out"
            error = f"agent exceeded its {timeout}s deadline"
        elif was_cancelled:
            status = "cancelled"
            error = "cancelled by coordinator"
        elif code == 0:
            status = "succeeded"
            error = None
        else:
            status = "failed"
            error = last_error or stderr_tail.decode("utf-8", "replace").strip()[-2_000:] or None

        if parse_errors:
            note = f"{parse_errors} malformed output peer record(s) ignored"
            error = f"{error}; {note}" if error else note

        self.store.finish(
            job_id, status, exit_code=code, error=error,
            output="".join(output), usage=usage,
        )

    async def _read_stdout(self, proc, log_path: Path, on_event, on_session,
                           counters: dict[str, int]) -> None:
        assert proc.stdout is not None
        session_id: str | None = None
        buffer = b""

        def handle(raw: bytes) -> None:
            nonlocal session_id
            if not raw:
                return
            try:
                parsed = opencode.parse_line(raw.decode("utf-8", "replace"))
            except opencode.ProtocolError:
                counters["parse_errors"] += 1
                return
            if parsed is None:
                return
            if parsed.session_id and parsed.session_id != session_id:
                session_id = parsed.session_id
                on_session(session_id)
            on_event(parsed.kind, parsed.text, parsed.meta)

        with open(log_path, "ab", buffering=0) as log:
            written = 0
            while True:
                chunk = await proc.stdout.read(65_536)
                if not chunk:
                    break
                if written < LOG_BYTES:
                    kept = chunk[: LOG_BYTES - written]
                    log.write(kept)
                    written += len(kept)
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    handle(line)
                if len(buffer) > opencode.MAX_LINE:
                    counters["parse_errors"] += 1
                    buffer = b""
            if buffer:
                handle(buffer)

    async def _read_stderr(self, proc, err_path: Path, tail: bytearray) -> None:
        assert proc.stderr is not None
        limit = self.settings.max_stderr_chars
        with open(err_path, "ab", buffering=0) as log:
            written = 0
            while True:
                chunk = await proc.stderr.read(8192)
                if not chunk:
                    break
                if written < STDERR_BYTES:
                    kept = chunk[: STDERR_BYTES - written]
                    log.write(kept)
                    written += len(kept)
                tail.extend(chunk)
                if len(tail) > limit:
                    del tail[: len(tail) - limit]

    async def _finish_readers(self, *tasks) -> None:
        for task in tasks:
            if task is not None:
                try:
                    await asyncio.wait_for(task, 5)
                except asyncio.TimeoutError:
                    task.cancel()
                except Exception:
                    pass

    # --------------------------------------------------------------- control

    async def _signal(self, proc: asyncio.subprocess.Process, sig: int) -> None:
        if proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    async def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.store.get(job_id)
        if not job:
            raise ManagerError(f"unknown agent: {job_id}")
        if job["status"] in TERMINAL:
            return self.snapshot(job_id)
        self.cancelling.add(job_id)
        proc = self.procs.get(job_id)
        if proc is None:
            task = self.tasks.get(job_id)
            if task is not None:
                task.cancel()
            self.store.finish(job_id, "cancelled", error="cancelled by coordinator")
            return self.snapshot(job_id)
        await self._signal(proc, signal.SIGTERM)

        async def escalate() -> None:
            await asyncio.sleep(3)
            if proc.returncode is None:
                await self._signal(proc, signal.SIGKILL)

        asyncio.create_task(escalate())
        return self.snapshot(job_id)

    async def cancel_all(self) -> None:
        tasks = list(self.tasks.items())
        for job_id, proc in list(self.procs.items()):
            self.cancelling.add(job_id)
            await self._signal(proc, signal.SIGTERM)
        if tasks:
            _, still_running = await asyncio.wait([task for _, task in tasks], timeout=3)
            for task in still_running:
                task.cancel()
            await asyncio.gather(*still_running, return_exceptions=True)
        for job_id, _ in tasks:
            job = self.store.get(job_id)
            if job and job["status"] in ("queued", "running"):
                self.store.finish(job_id, "cancelled", error="cancelled by server shutdown")

    async def shutdown(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.shutting_down = True
        await self.cancel_all()
        self.store.close()
        if not self._lock.closed:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
            self._lock.close()

    # ------------------------------------------------------------------ read

    def snapshot(self, job_id: str, *, events: int = 0,
                 output_chars: int = 0) -> dict[str, Any]:
        job = self.store.get(job_id)
        if not job:
            raise ManagerError(f"unknown agent: {job_id}")
        result: dict[str, Any] = {
            "id": job["id"],
            "label": job["label"],
            "status": job["status"],
            "model": job["model"],
            "workspace": job["workspace"],
            "session_id": job["session_id"],
            "exit_code": job["exit_code"],
            "error": job["error"],
            "created_at": job["created_at"],
            "ended_at": job["ended_at"],
            "timeout_seconds": job["timeout_seconds"],
            "continued_from": job["continued_from"],
            "log_path": str(self.settings.logs_dir / f"{job_id}.jsonl"),
            "stderr_path": str(self.settings.logs_dir / f"{job_id}.stderr"),
        }
        if job["usage"]:
            result["usage"] = json.loads(job["usage"])
        if job["permissions"]:
            try:
                result["permissions"] = json.loads(job["permissions"])
            except ValueError:
                result["permissions"] = job["permissions"]
        if job["permission_changes"]:
            try:
                result["permission_changes"] = json.loads(job["permission_changes"])
            except ValueError:
                result["permission_changes"] = job["permission_changes"]
        if output_chars:
            output = job["output"] or ""
            result["output"] = output[-output_chars:] if output_chars > 0 else output
            result["output_truncated"] = len(output) > output_chars
        if events:
            result["events"] = self.store.events(job_id, events)
        return result

    def list(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return [
            {key: job[key] for key in (
                "id", "label", "status", "model", "session_id", "exit_code",
                "error", "created_at", "ended_at",
            )}
            for job in self.store.list(status=status, limit=limit)
        ]

    async def wait(self, job_ids: list[str] | None, timeout_seconds: int,
                   mode: str = "all") -> dict[str, Any]:
        if timeout_seconds < 0 or timeout_seconds > 3600:
            raise ManagerError("timeout_seconds must be between 0 and 3600")
        if job_ids:
            for job_id in job_ids:
                if not self.store.get(job_id):
                    raise ManagerError(f"unknown agent: {job_id}")
        else:
            job_ids = [job["id"] for job in self.store.list(limit=200)
                       if job["status"] not in TERMINAL]
        if not job_ids:
            return {"timed_out": False, "agents": []}
        if mode not in ("all", "any"):
            raise ManagerError("mode must be 'all' or 'any'")
        deadline = time.monotonic() + timeout_seconds
        while True:
            agents = [self.snapshot(job_id) for job_id in job_ids]
            done = [a for a in agents if a["status"] in TERMINAL]
            if (mode == "any" and done) or (mode == "all" and len(done) == len(agents)):
                return {"timed_out": False, "agents": agents}
            if time.monotonic() >= deadline:
                return {"timed_out": True, "agents": agents}
            await asyncio.sleep(0.2)
