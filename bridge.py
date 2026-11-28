"""SynthEyes <-> Python bridge used by the MCP server.

Owns the single SyPy3 connection to one local SynthEyes instance and makes it
safe to drive from an MCP server:

* one lock serialises every SyPy call (the listener protocol is a single
  stateful socket; interleaved commands would desync it),
* stdout is redirected to stderr while SyPy runs (stdout is the MCP JSON-RPC
  channel and any stray print would corrupt it),
* connection loss is detected and surfaced; the next call relaunches or
  reconnects,
* undo blocks are always closed (Accept on success, Cancel on error).

Nothing here depends on the folder it lives in. Paths come from environment
variables (see Config).
"""
from __future__ import annotations

import contextlib
import math
import os
import random
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable

import SyPy3
from SyPy3 import sypy, syconfig, syobj, sytrans


# --------------------------------------------------------------------------
# Config (environment overridable)
# --------------------------------------------------------------------------

class Config:
    # Where SynthEyes lives. Default is the relocated install on L:.
    exe = os.environ.get(
        "SYNTHEYES_EXE", r"L:\Apps\BorisFX\SynthEyes 2026\SynthEyes64.exe"
    )
    # Seconds to wait for a freshly launched SynthEyes to start listening
    # (cold start includes license checkout, so be generous).
    launch_wait = float(os.environ.get("SYNTHEYES_LAUNCH_WAIT", "60"))
    # Socket timeout for one command. A timeout leaves the stream desynced, so
    # it is treated as a lost connection. Long jobs run via ...AndContinue.
    timeout = float(os.environ.get("SYNTHEYES_TIMEOUT", "300"))
    # Private port range used for the listener (SyPy default range).
    port_lo, port_hi = 59800, 60000


class BridgeError(RuntimeError):
    """Operational problem the caller should read (not a bug)."""


# --------------------------------------------------------------------------
# Fix for a bug in SyPy3: SyPyCore.Send() mishandles partial socket writes.
# It does `msg = msg[0:took]` (resends the head of the buffer) instead of
# skipping the bytes already sent, which corrupts large payloads.
# --------------------------------------------------------------------------

def _send_fixed(self, msg):
    if not self.conn_open:
        return False
    if self.debug > 0:
        print("Sending: ", msg, file=sys.stderr)
    try:
        self.conn_socket.sendall(msg.encode())
    except OSError:
        self.conn_open = False
        try:
            self.conn_socket.close()
        except OSError:
            pass
        return False
    return True


sypy.SyPyCore.Send = _send_fixed


# --------------------------------------------------------------------------
# Fix for a second SyPy3 bug: SyPyCore.Sync() decodes every 4096-byte recv()
# chunk on its own. A multi-byte UTF-8 character split across two chunks (or
# any non-UTF-8 byte, e.g. a cp1252 label) raises UnicodeDecodeError halfway
# through a reply, and the rest of that reply stays in the socket: every later
# call then reads the previous call's answer (seen as open_scene returning `1`
# and a Lens Workflow run on the wrong scene). Here the whole reply is read as
# bytes up to the terminating newline and decoded once; if the read itself
# fails the socket is closed, so the next call reconnects on a clean stream
# instead of reading stale bytes.
# --------------------------------------------------------------------------

_original_sync = sypy.SyPyCore.Sync


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


class _ReplyBytes:
    """Stands in for the socket while the original parser runs: hands it the
    already-read, already-decoded reply in one piece."""

    def __init__(self, text: str):
        self._data = text.encode("utf-8")

    def recv(self, _n):
        d, self._data = self._data, b""
        return d


def _sync_fixed(self):
    if not self.conn_open:
        self.ClearResults()
        return 0
    sock = self.conn_socket
    raw = b""
    try:
        sock.sendall(b"\n")                 # echo-back of this is the sync point
        while True:
            more = sock.recv(65536)
            if not more:                    # EOF: SynthEyes went away
                self.conn_open = False
                sock.close()
                break
            raw += more
            if b"\n" in more:
                break
    except BaseException:
        # Desynced mid-reply: never reuse this stream.
        self.conn_open = False
        try:
            sock.close()
        except OSError:
            pass
        raise
    if not raw.endswith(b"\n"):
        raw += b"\n"
    # Re-run SyPy's own tokenizer on the complete reply (it re-encodes and
    # decodes as UTF-8, which is lossless for the text we just decoded).
    text = _decode(raw)
    self.conn_socket = _ReplyBytes(text)
    self.Send = lambda _m: True              # the parser sends "\n" first
    try:
        return _original_sync(self)
    finally:
        del self.Send                        # back to the class method
        self.conn_socket = sock


sypy.SyPyCore.Sync = _sync_fixed


# --------------------------------------------------------------------------
# Serialisation of SyPy values to JSON-safe data
# --------------------------------------------------------------------------

def _num(x: float) -> Any:
    return x if math.isfinite(x) else str(x)


def to_json(v: Any, depth: int = 0) -> Any:
    """Convert SyPy return values (SyObj, SyTrans, lists, ...) to JSON data.

    Uses isinstance only: SyObj/SyTrans forward unknown attribute access to
    SynthEyes, so hasattr()/getattr() probing would trigger round trips.
    """
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return _num(v)
    if isinstance(v, (list, tuple)):
        return [to_json(x, depth + 1) for x in v]
    if isinstance(v, dict):
        return {str(k): to_json(x, depth + 1) for k, x in v.items()}
    if isinstance(v, sytrans.SyTrans):
        m = v.m
        return {"_type": "XFM", "rows": to_json(list(m)), "pos": to_json(m[3])}
    if isinstance(v, syobj.SyObj):
        d = {"_type": v.type, "uid": v.uniqueID}
        if depth < 3 and v.type not in ("GLOBAL", "SCENE"):
            try:
                d["name"] = v.Get("nm")
            except Exception:
                pass
        return d
    return repr(v)


# --------------------------------------------------------------------------
# Bridge
# --------------------------------------------------------------------------

def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


STATE_FILE = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
    "SynthEyesMCP", "session.json",
)


def spawn_outside_job(args: list[str], cwd: str, hidden: bool = False) -> tuple[int, bool]:
    """Start a process that outlives this server (see Bridge._spawn_detached).
    Returns (pid, detached). hidden=True starts it with no visible window.
    Falls back to a plain detached child (detached=False: dies with the server)."""
    si = ("$si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly "
          "-Property @{ShowWindow=[uint16]0}; " if hidden else "")
    arg_si = "; ProcessStartupInformation=$si" if hidden else ""
    ps = (si + "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
          "-Arguments @{CommandLine=$env:SYN_CMDLINE; CurrentDirectory=$env:SYN_CWD"
          + arg_si + "}; "
          "if ($r.ReturnValue -ne 0) { exit (100 + [int]$r.ReturnValue) }; $r.ProcessId")
    env = dict(os.environ, SYN_CMDLINE=subprocess.list2cmdline(args), SYN_CWD=cwd)
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            env=env, capture_output=True, text=True, timeout=45,
            creationflags=0x08000000)  # CREATE_NO_WINDOW
        if out.returncode == 0 and out.stdout.strip().isdigit():
            return int(out.stdout.strip()), True
        print(f"WMI launch failed ({out.returncode}): {out.stderr.strip()[:300]}",
              file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"WMI launch failed: {e}", file=sys.stderr)
    flags = 0x00000008 | 0x00000200                  # DETACHED | NEW_PROCESS_GROUP
    if hidden:
        flags |= 0x08000000                          # CREATE_NO_WINDOW
    proc = subprocess.Popen(
        args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
    return proc.pid, False


def _pid_alive(pid: int) -> bool:
    """True if a process with this pid exists. Uses OpenProcess; never signals
    the process (os.kill on Windows would TERMINATE it)."""
    if not pid:
        return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
    finally:
        k32.CloseHandle(h)


class Bridge:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.hlev: SyPy3.sylevel.SyLevel | None = None
        self.port = 0
        self.pin = ""
        self.pid = 0
        self.detached = True    # False only if the WMI launch had to fall back
        # Set when SynthEyes died under us (crash, killed). Until the caller
        # explicitly launches again, calls refuse instead of silently starting
        # an EMPTY SynthEyes and letting exports/saves "succeed" on nothing.
        self.lost: str | None = None

    # ---- session state shared across server restarts ----------------------
    # Claude starts a fresh server per session, but SynthEyes (with the
    # artist's scene) outlives it. The port/PIN of the instance we launched are
    # kept in a small per-user file so the next server can reattach instead of
    # launching a second SynthEyes. The PIN only guards a localhost listener.

    def _save_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            import json
            with open(STATE_FILE, "w") as f:
                json.dump({"pid": self.pid, "port": self.port, "pin": self.pin,
                           "exe": Config.exe}, f)
        except OSError:
            pass

    @staticmethod
    def _clear_state() -> None:
        try:
            os.remove(STATE_FILE)
        except OSError:
            pass

    def reattach(self) -> bool:
        """Connect to a SynthEyes started by an earlier server, if it is still
        running. Never launches anything."""
        with self.lock:
            if self.connected():
                return True
            try:
                import json
                with open(STATE_FILE) as f:
                    st = json.load(f)
                pid, port, pin = int(st["pid"]), int(st["port"]), str(st["pin"])
            except (OSError, ValueError, KeyError, TypeError):
                return False
            if not _pid_alive(pid):
                self._clear_state()
                return False
            self.pid, self.port, self.pin = pid, port, pin
            if self._try_open():
                return True
            # Process exists but nothing answers on that port/pin: stale.
            self.pid = self.port = 0
            self.pin = ""
            self._clear_state()
            return False

    # ---- connection state -------------------------------------------------

    def connected(self) -> bool:
        h = self.hlev
        return bool(h is not None and h.core is not None and h.core.OK())

    def _drop(self) -> None:
        """Forget the connection (never touches the SynthEyes process)."""
        h, self.hlev = self.hlev, None
        if h is not None and h.core is not None:
            try:
                h.core.Close()
            except Exception:
                pass

    def _try_open(self) -> bool:
        h = SyPy3.SyLevel()
        h.SetPath(Config.exe)
        if not h.OpenExisting(self.port, self.pin):
            return False
        h.core.conn_socket.settimeout(Config.timeout)
        # Prove the stream is in step before handing it out: a fresh
        # connection must answer a version query with a version string.
        try:
            v = h.Version()
        except Exception:
            v = None
        if not (isinstance(v, str) and v[:1].isdigit()):
            try:
                h.core.Close()
            except Exception:
                pass
            return False
        self.hlev = h
        return True

    def process_alive(self) -> bool:
        return _pid_alive(self.pid)

    def launch(self, sni: str = "") -> None:
        """Start a new SynthEyes, or reattach to one an earlier server (or an
        earlier connection of this one) started and that is still running."""
        with self.lock:
            if self.connected():
                return
            if self.process_alive() and self.port and self._try_open():
                return
            if self.reattach():
                if sni:
                    raise BridgeError(
                        "SynthEyes is already running with a scene; use "
                        "open_scene instead of launch(scene_file=...)"
                    )
                return
            if not os.path.isfile(Config.exe):
                raise BridgeError(
                    f"SynthEyes executable not found: {Config.exe} "
                    "(set SYNTHEYES_EXE)"
                )
            self._drop()
            self.port = self._pick_port()
            self.pin = syconfig.RandomPin()
            h = SyPy3.SyLevel()
            h.SetPath(Config.exe)
            args = h.SynArgList(self.port, self.pin)
            if sni:
                args.append(sni)
            self.pid = self._spawn_detached(args)
            deadline = time.time() + Config.launch_wait
            time.sleep(0.5)
            while time.time() < deadline:
                if not _pid_alive(self.pid):
                    self.pid = 0
                    raise BridgeError("SynthEyes exited during startup")
                if self._try_open():
                    self._save_state()
                    return
                time.sleep(0.25)
            raise BridgeError(
                f"SynthEyes started but never accepted a connection on port "
                f"{self.port} within {Config.launch_wait:.0f}s"
            )

    def _spawn_detached(self, args: list[str]) -> int:
        """Start SynthEyes so it OUTLIVES this server; returns its pid.

        MCP clients run servers inside a kill-on-close Windows job object that
        forbids breakaway (the official MCP Python client does exactly this),
        so a normal child process, even a "detached" one, dies with the server
        and takes the artist's scene with it. The reliable way out is to have a
        process outside the job create it: WMI's Win32_Process.Create (parent is
        the WMI service, same interactive session, normal visible window).
        Falls back to a plain detached child, in which case `self.detached` is
        False and the instance will not survive the server.
        """
        pid, self.detached = spawn_outside_job(args, os.path.dirname(args[0]))
        return pid

    @staticmethod
    def _pick_port() -> int:
        ports = list(range(Config.port_lo, Config.port_hi))
        random.shuffle(ports)
        for p in ports:
            if _port_free(p):
                return p
        raise BridgeError("no free listener port")

    def disconnect(self) -> None:
        """Close our socket only. SynthEyes keeps running with its scene, and
        the saved session lets the next server reattach to it."""
        with self.lock:
            self._drop()

    def forget_session(self) -> None:
        """SynthEyes was deliberately closed: drop socket and saved session."""
        with self.lock:
            self._drop()
            self.pid = self.port = 0
            self.pin = ""
            self._clear_state()

    # ---- running calls ----------------------------------------------------

    def call(self, fn: Callable[[Any], Any], *, auto_launch: bool = True) -> Any:
        """Run fn(hlev) under the lock with stdout protected.

        On a lost connection raises BridgeError and forgets the socket so the
        next call can relaunch/reattach.
        """
        with self.lock:
            if not self.connected():
                if not auto_launch:
                    raise BridgeError("not connected to SynthEyes (use launch)")
                if self.lost:
                    raise BridgeError(
                        f"{self.lost}. Its unsaved work is gone. Not starting a new, "
                        "empty SynthEyes on my own: call `launch` to start one, then "
                        "open_scene the last saved .sni")
                self.launch()
            h = self.hlev
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    return fn(h)
            except BridgeError:
                raise
            except (OSError, ConnectionError, socket.timeout) as e:
                self._drop()
                self._note_loss()
                raise BridgeError(
                    f"connection to SynthEyes lost ({type(e).__name__}: {e})"
                    + ("; SynthEyes is no longer running" if self.lost else
                       "; call launch to reconnect")
                ) from e
            except Exception as e:
                # SyPy marks the socket closed without raising on EOF.
                if h.core is None or not h.core.OK():
                    self._drop()
                    self._note_loss()
                    raise BridgeError(
                        f"SynthEyes closed the connection ({type(e).__name__}: {e})"
                    ) from e
                raise

    def _note_loss(self) -> None:
        """After a lost connection: if the process is gone, remember that."""
        for _ in range(8):                  # a crashing process takes a moment
            if not self.process_alive():
                self.lost = (f"SynthEyes (pid {self.pid}) exited unexpectedly "
                             f"at {time.strftime('%H:%M:%S')} (crash or killed)")
                self._clear_state()
                return
            time.sleep(0.25)

    def acknowledge_loss(self) -> None:
        self.lost = None

    # ---- helpers usable inside call() ------------------------------------

    @staticmethod
    @contextlib.contextmanager
    def undo(h, title: str):
        """Begin/Accept around scene changes; Cancel on any error."""
        h.Begin()
        try:
            yield
        except BaseException:
            if h.InUndo():
                h.Cancel()
            raise
        else:
            h.Accept(title)

    @staticmethod
    def close_stray_undo(h) -> bool:
        """If user code left an undo block open, cancel it. True if it did."""
        try:
            if h.InUndo():
                while h.InUndo():
                    h.Cancel()
                return True
        except Exception:
            pass
        return False


bridge = Bridge()
