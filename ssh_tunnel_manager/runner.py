"""Background SSH process supervisor with port probing and auto-reconnect."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Callable

from .command import build_ssh_argv, format_shell_command
from .i18n import tr
from .models import TunnelConfig


class TunnelState(str, Enum):
    """Lifecycle states for a managed SSH tunnel."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    RECONNECTING = "reconnecting"
    ERROR = "error"


RECONNECT_BACKOFF_SECONDS = (2, 4, 8, 15)
MAX_LOG_LINES = 300


def _probe_host(bind_addr: str) -> str:
    cleaned = (bind_addr or "127.0.0.1").strip().strip("[]")
    if cleaned in ("", "0.0.0.0", "*"):
        return "127.0.0.1"
    if cleaned == "::":
        return "::1"
    return cleaned


def _is_tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_askpass() -> str | None:
    for candidate in ("/usr/bin/ksshaskpass", "/usr/bin/ssh-askpass"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    for binary in ("ksshaskpass", "ssh-askpass"):
        found = shutil.which(binary)
        if found:
            return found
    return None


@dataclass
class TunnelRuntime:
    """Mutable runtime state for a single tunnel."""

    tunnel_id: str
    state: TunnelState = TunnelState.STOPPED
    pid: int | None = None
    last_error: str = ""
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_LOG_LINES))
    process: subprocess.Popen[str] | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    worker: threading.Thread | None = None


class TunnelManager:
    """Manage lifecycle, monitoring, logging, and shutdown of SSH tunnels."""

    def __init__(
        self,
        on_state_change: Callable[[str, TunnelState, int | None, str], None] | None = None,
        on_log: Callable[[str, str], None] | None = None,
        lang_getter: Callable[[], str] | None = None,
    ) -> None:
        self._on_state_change = on_state_change
        self._on_log = on_log
        self._lang_getter = lang_getter
        self._lock = threading.RLock()
        self._runtimes: dict[str, TunnelRuntime] = {}
        self._askpass = _find_askpass()

    def _lang(self) -> str:
        if self._lang_getter is not None:
            return self._lang_getter()
        return "en"

    def get_runtime(self, tunnel_id: str) -> TunnelRuntime:
        """Return or create the runtime record for a tunnel."""
        with self._lock:
            rt = self._runtimes.get(tunnel_id)
            if rt is None:
                rt = TunnelRuntime(tunnel_id=tunnel_id)
                self._runtimes[tunnel_id] = rt
            return rt

    def get_logs(self, tunnel_id: str) -> list[str]:
        """Return a snapshot of log lines for the given tunnel."""
        with self._lock:
            rt = self._runtimes.get(tunnel_id)
            return list(rt.logs) if rt else []

    def clear_logs(self, tunnel_id: str) -> None:
        """Clear stored logs for the given tunnel."""
        with self._lock:
            rt = self._runtimes.get(tunnel_id)
            if rt:
                rt.logs.clear()

    def is_active(self, tunnel_id: str) -> bool:
        """Return True if tunnel is starting, running, or reconnecting."""
        with self._lock:
            rt = self._runtimes.get(tunnel_id)
            return rt is not None and rt.state in (
                TunnelState.STARTING,
                TunnelState.RUNNING,
                TunnelState.RECONNECTING,
            )

    def active_count(self) -> int:
        """Return the number of currently active or reconnecting tunnels."""
        with self._lock:
            return sum(1 for tid in self._runtimes if self.is_active(tid))

    def start(self, cfg: TunnelConfig) -> None:
        """Start a tunnel asynchronously in a supervised background thread."""
        with self._lock:
            rt = self.get_runtime(cfg.id)
            if rt.worker is not None and rt.worker.is_alive():
                return
            rt.stop_event.clear()
            rt.last_error = ""
            self._set_state(rt, TunnelState.STARTING, None, "")
            worker = threading.Thread(
                target=self._run_loop,
                args=(cfg, rt),
                name=f"tunnel-{cfg.id}",
                daemon=True,
            )
            rt.worker = worker
            worker.start()

    def stop(self, tunnel_id: str, wait_timeout: float = 2.5) -> None:
        """Stop an active or reconnecting tunnel and wait for cleanup."""
        with self._lock:
            rt = self._runtimes.get(tunnel_id)
            if rt is None:
                return
            rt.stop_event.set()
            proc = rt.process
            worker = rt.worker

        if proc is not None and proc.poll() is None:
            self._terminate_process(proc)

        if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
            worker.join(timeout=wait_timeout)

        with self._lock:
            if rt.process is None or rt.process.poll() is not None:
                rt.process = None
                self._set_state(rt, TunnelState.STOPPED, None, "")

    def stop_all(self, wait_timeout: float = 2.5) -> None:
        """Stop all active tunnels cleanly."""
        with self._lock:
            tunnel_ids = list(self._runtimes.keys())
            for tid in tunnel_ids:
                rt = self._runtimes[tid]
                rt.stop_event.set()
                if rt.process is not None and rt.process.poll() is None:
                    self._terminate_process(rt.process)

        deadline = time.monotonic() + wait_timeout
        for tid in tunnel_ids:
            with self._lock:
                rt = self._runtimes.get(tid)
                worker = rt.worker if rt else None
            if worker is not None and worker.is_alive():
                remaining = max(0.05, deadline - time.monotonic())
                worker.join(timeout=remaining)

        with self._lock:
            for tid in tunnel_ids:
                rt = self._runtimes.get(tid)
                if rt is None:
                    continue
                if rt.process is not None and rt.process.poll() is None:
                    self._kill_process(rt.process)
                rt.process = None
                self._set_state(rt, TunnelState.STOPPED, None, "")

    def _run_loop(self, cfg: TunnelConfig, rt: TunnelRuntime) -> None:
        attempt = 0
        self._append_log(rt, tr("runner_prepare", self._lang(), cmd=format_shell_command(cfg)))

        while not rt.stop_event.is_set():
            argv = build_ssh_argv(cfg)
            env = os.environ.copy()
            if self._askpass:
                env.setdefault("SSH_ASKPASS", self._askpass)
                env.setdefault("SSH_ASKPASS_REQUIRE", "prefer")

            self._set_state(rt, TunnelState.STARTING, None, "")
            self._append_log(rt, tr("runner_starting", self._lang(), attempt=attempt + 1))

            try:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                    env=env,
                )
            except OSError as exc:
                err = tr("runner_spawn_error", self._lang(), err=exc)
                self._append_log(rt, err)
                self._set_state(rt, TunnelState.ERROR, None, err)
                return

            with self._lock:
                rt.process = proc
            self._set_state(rt, TunnelState.STARTING, proc.pid, "")

            reader = threading.Thread(
                target=self._read_output,
                args=(proc, rt),
                name=f"tunnel-log-{cfg.id}",
                daemon=True,
            )
            reader.start()

            established = self._wait_until_running(cfg, rt, proc)
            if established:
                attempt = 0
                self._append_log(rt, tr("runner_established", self._lang(), pid=proc.pid))
                self._set_state(rt, TunnelState.RUNNING, proc.pid, "")
                while proc.poll() is None and not rt.stop_event.is_set():
                    rt.stop_event.wait(0.3)

            if rt.stop_event.is_set():
                if proc.poll() is None:
                    self._terminate_process(proc)
                reader.join(timeout=1.0)
                with self._lock:
                    rt.process = None
                self._append_log(rt, tr("runner_stopped", self._lang()))
                self._set_state(rt, TunnelState.STOPPED, None, "")
                return

            rc = proc.wait()
            reader.join(timeout=1.0)
            with self._lock:
                rt.process = None

            err_msg = tr("runner_exited", self._lang(), code=rc)
            self._append_log(rt, err_msg)

            if not cfg.auto_reconnect:
                self._set_state(rt, TunnelState.ERROR, None, err_msg)
                return

            delay = RECONNECT_BACKOFF_SECONDS[min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
            attempt += 1
            self._append_log(rt, tr("runner_reconnecting", self._lang(), delay=delay))
            self._set_state(rt, TunnelState.RECONNECTING, None, err_msg)
            if rt.stop_event.wait(delay):
                self._append_log(rt, tr("runner_reconnect_cancelled", self._lang()))
                self._set_state(rt, TunnelState.STOPPED, None, "")
                return

    def _wait_until_running(
        self,
        cfg: TunnelConfig,
        rt: TunnelRuntime,
        proc: subprocess.Popen[str],
    ) -> bool:
        if cfg.tunnel_type in ("local", "dynamic"):
            probe_host = _probe_host(cfg.local_bind_addr)
            while proc.poll() is None and not rt.stop_event.is_set():
                if _is_tcp_port_open(probe_host, cfg.local_port, timeout=0.2):
                    return True
                rt.stop_event.wait(0.25)
            return False

        # For remote forwarding (-R), local port is not opened; verify process stays alive for 2s.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if rt.stop_event.is_set() or proc.poll() is not None:
                return False
            rt.stop_event.wait(0.2)
        return proc.poll() is None and not rt.stop_event.is_set()

    def _read_output(self, proc: subprocess.Popen[str], rt: TunnelRuntime) -> None:
        if proc.stdout is None:
            return
        try:
            with proc.stdout:
                for line in proc.stdout:
                    stripped = line.rstrip("\r\n")
                    if stripped:
                        self._append_log(rt, stripped)
        except Exception:
            pass

    def _terminate_process(self, proc: subprocess.Popen[str]) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                return
        try:
            proc.wait(timeout=1.8)
        except subprocess.TimeoutExpired:
            self._kill_process(proc)

    def _kill_process(self, proc: subprocess.Popen[str]) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass

    def _set_state(
        self,
        rt: TunnelRuntime,
        state: TunnelState,
        pid: int | None,
        last_error: str,
    ) -> None:
        with self._lock:
            rt.state = state
            rt.pid = pid
            rt.last_error = last_error
        if self._on_state_change is not None:
            self._on_state_change(rt.tunnel_id, state, pid, last_error)

    def _append_log(self, rt: TunnelRuntime, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        formatted = f"[{ts}] {message}"
        with self._lock:
            rt.logs.append(formatted)
        if self._on_log is not None:
            self._on_log(rt.tunnel_id, formatted)
