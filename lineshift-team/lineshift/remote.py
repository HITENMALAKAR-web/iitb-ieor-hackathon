"""Run an agent outside the simulator process: as a local process or in a locked-down container.

The agent and the simulator talk JSON, one message per line, over the agent's standard input and
output. The simulator sends:

    {"type": "reset", "info": {...}}        -> agent replies {"ok": true}
    {"type": "act", "obs": {...}}            -> agent replies {"action": {...}}
    {"type": "close"}                        -> agent exits

Inside the container the team's code runs under `python -m lineshift.agent_server agent.py:Agent`.
Anything the team prints goes to standard error, so it cannot corrupt the protocol.

Agent specs understood by `lineshift.scoring.load_agent`:
    cmd:<command line>          a local process speaking the protocol (for testing)
    container:<image>           a container started with no network, read-only file system,
                                memory, CPU and process limits, as an unprivileged user
"""
import json
import os
import queue
import shlex
import shutil
import subprocess
import threading
import time

CONTAINER_LIMITS = {"memory": "2g", "cpus": "1", "pids": "128", "tmp": "64m", "user": "10001:10001"}


class AgentProcessError(RuntimeError):
    """The agent process hung, died or broke the protocol: the agent forfeits the game."""
    fatal = True


class AgentReportedError(RuntimeError):
    """The agent's own code raised an exception: it gets an empty plan for that quarter."""
    fatal = False


class ProcessAgent:
    """Client side of the protocol: starts a process and forwards reset/act calls to it.

    Every call has a timeout. If the process does not answer in time it is killed, and act()
    raises; the duel then counts the time against the agent's thinking budget (and the agent
    forfeits when the budget is gone).
    """
    name = "process"

    def __init__(self, command, call_timeout=600.0, startup_timeout=120.0):
        if isinstance(command, list):
            self.command = command
        else:   # Windows-style split keeps quotes around paths; strip them
            self.command = [c[1:-1] if len(c) > 1 and c[0] == c[-1] and c[0] in "\"'" else c
                            for c in shlex.split(command, posix=(os.name != "nt"))]
        self.call_timeout = call_timeout
        self.startup_timeout = startup_timeout
        self.proc = None
        self._lines = queue.Queue()
        self.stderr_tail = []

    # ------------------------------------------------------------ process plumbing
    def _start(self):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", bufsize=1, creationflags=flags)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self):
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _read_stderr(self):
        for line in self.proc.stderr:
            self.stderr_tail = (self.stderr_tail + [line.rstrip()])[-20:]

    def _call(self, msg, timeout):
        if self.proc is None or self.proc.poll() is not None:
            raise AgentProcessError("agent process is not running" + self._tail())
        try:
            self.proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise AgentProcessError(f"cannot write to agent: {e}{self._tail()}")
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            self.kill()
            raise AgentProcessError(f"agent did not answer within {timeout:.0f} s")
        if line is None:
            raise AgentProcessError("agent process ended" + self._tail())
        try:
            return json.loads(line)
        except ValueError:
            raise AgentProcessError(f"agent sent something that is not JSON: {line[:200]!r}")

    def _tail(self):
        return ("; last error output: " + " | ".join(self.stderr_tail[-5:])) if self.stderr_tail else ""

    def kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(json.dumps({"type": "close"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=5)
            except Exception:
                self.kill()

    def __del__(self):
        try:
            self.kill()
        except Exception:
            pass

    # ------------------------------------------------------------ agent interface
    def reset(self, info):
        self._start()
        reply = self._call({"type": "reset", "info": info}, self.startup_timeout)
        if not reply.get("ok"):
            raise AgentProcessError(f"agent failed to start: {reply.get('error')}")

    def act(self, obs):
        reply = self._call({"type": "act", "obs": obs}, self.call_timeout)
        if "error" in reply:
            raise AgentReportedError(f"agent error: {reply['error']}")
        return reply.get("action") or {}


def container_engine():
    """podman or docker, whichever is installed (podman preferred: rootless, no licence needed)."""
    for e in ("podman", "docker"):
        if shutil.which(e):
            return e
    return None


def container_command(image, engine=None, limits=None):
    """The locked-down `run` command for one agent container."""
    L = dict(CONTAINER_LIMITS, **(limits or {}))
    engine = engine or container_engine() or "podman"
    return [engine, "run", "--rm", "-i",
            "--network=none",                      # no internet, no access to the host network
            "--read-only", "--tmpfs", f"/tmp:rw,size={L['tmp']}",
            "--memory", L["memory"], "--memory-swap", L["memory"],
            "--cpus", L["cpus"], "--pids-limit", L["pids"],
            "--user", L["user"],
            "--cap-drop=ALL", "--security-opt", "no-new-privileges",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            image]


class ContainerAgent(ProcessAgent):
    name = "container"

    def __init__(self, image, call_timeout=600.0, engine=None, limits=None):
        super().__init__(container_command(image, engine, limits), call_timeout=call_timeout)
        self.image = image


def agent_from_spec(spec):
    if spec.startswith("container:"):
        return ContainerAgent(spec[len("container:"):])
    if spec.startswith("cmd:"):
        return ProcessAgent(spec[len("cmd:"):])
    raise ValueError(spec)
