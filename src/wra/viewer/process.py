"""Running the redesign pipeline from the admin console.

One run at a time, on purpose: a WRA run holds the Ollama server and the output
directory, and two concurrent runs would fight over both. The child's console
output goes to its own file under the log directory so the console can tail it
the same way it tails everything else.
"""

import io
import logging
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

from wra.core.publication import RUN_STATE_ENV, is_slug, recover_publication
from .security import PASSWORD_ENV

DEFAULT_COMMAND = (sys.executable, "-m", "wra.cli")
logger = logging.getLogger(__name__)


@dataclass
class RunProcess:
    command: list[str]
    log_path: Path
    started_at: datetime
    popen: subprocess.Popen
    log_handle: io.TextIOBase | None = None
    stopped: bool = False

    @property
    def pid(self) -> int:
        return self.popen.pid

    @property
    def returncode(self) -> int | None:
        return self.popen.poll()

    @property
    def running(self) -> bool:
        return self.returncode is None

    def close_log(self) -> None:
        """Release our end of the output file; the child holds its own."""
        if self.log_handle is not None and not self.log_handle.closed:
            self.log_handle.close()

    @property
    def state(self) -> str:
        if self.running:
            return "running"
        if self.stopped:
            return "stopped"
        return "finished" if self.returncode == 0 else "failed"


class ProcessManager:
    """Owns the single pipeline child process the console may start."""

    def __init__(self, log_dir: Path, command: list[str] | None = None, *, output_root: Path | None = None) -> None:
        self._log_dir = Path(log_dir)
        self._command = list(command) if command else list(DEFAULT_COMMAND)
        self._lock = Lock()
        self._current: RunProcess | None = None
        self._output_root = output_root.resolve() if output_root is not None else None

    def _finish(self, current: RunProcess) -> None:
        current.close_log()
        marker = current.log_path.with_suffix(".run")
        if self._output_root is None or not marker.is_file():
            return
        try:
            run_dir = Path(marker.read_text(encoding="utf-8").strip())
            trusted_roots = {self._output_root, Path("output").resolve()}
            if run_dir.parent in trusted_roots and is_slug(run_dir.name) and run_dir.name.startswith("run_"):
                if run_dir.resolve() == run_dir and run_dir.is_dir():
                    recover_publication(run_dir)
        except Exception:
            logger.warning("Could not restore the stopped run's publication exports", exc_info=True)
        finally:
            try:
                marker.unlink()
            except OSError:
                logger.warning("Could not remove the run marker %s", marker, exc_info=True)

    @property
    def command(self) -> list[str]:
        return list(self._command)

    @property
    def current(self) -> RunProcess | None:
        """The last run, with a finished child's output file closed first.

        Nothing here waits on the child, so an exited process is noticed on the
        next look at it - which is what every console page does.
        """
        with self._lock:
            current = self._current
            if current is not None and not current.running:
                self._finish(current)
            return current

    @property
    def running(self) -> bool:
        return self._current is not None and self._current.running

    def start(self) -> RunProcess:
        with self._lock:
            if self.running:
                raise RuntimeError("이미 실행 중인 프로세스가 있습니다.")
            if self._current is not None:
                self._finish(self._current)
            self._log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self._log_dir / f"console_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex}.log"
            handle = log_path.open("x", encoding="utf-8", buffering=1)
            env = _child_env()
            if self._output_root is not None:
                env[RUN_STATE_ENV] = str(log_path.with_suffix(".run"))
            # A child started from the console inherits the server's working
            # directory, which is where the relative config/, input/ and output/
            # paths are resolved from.
            try:
                popen = subprocess.Popen(self._command, stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", env=env, **_platform_flags())
            except BaseException:
                handle.close()
                raise
            self._current = RunProcess(list(self._command), log_path, datetime.now(), popen, handle)
            return self._current

    def stop(self) -> bool:
        """Ask the running child to exit. False when nothing was running."""
        with self._lock:
            current = self._current
            if current is None or not current.running or current.stopped:
                return False
            current.stopped = True
            # Ask first: a run holds the output directory, and killing it
            # outright leaves a half-written run behind.
            _interrupt(current.popen)
        try:
            current.popen.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill(current.popen)
            try:
                current.popen.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # Unkillable child; the handle still has to go back.
                pass
        finally:
            with self._lock:
                current.close_log()
                if not current.running:
                    self._finish(current)
        return True


def _kill(popen: subprocess.Popen) -> None:
    """Kill the child and everything it spawned.

    On POSIX the child leads its own process group (``start_new_session=True``),
    so the kill goes to the whole group. On Windows a plain kill leaves
    grandchildren running while the state says the process has stopped, so
    ``taskkill /T`` walks the tree instead.
    """
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(popen.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
            return
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(popen.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    popen.kill()


def _interrupt(popen: subprocess.Popen) -> None:
    if sys.platform == "win32":
        try:
            popen.send_signal(signal.CTRL_BREAK_EVENT)
            return
        except (OSError, ValueError):
            pass
    else:
        try:
            os.killpg(popen.pid, signal.SIGTERM)
            return
        except OSError:
            pass
    popen.terminate()


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop(PASSWORD_ENV, None)
    # The console reads the child's log file as UTF-8; a cp949 console would
    # otherwise mangle the Korean log lines on the way in.
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _platform_flags() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}
