"""Offline test of bridge.py's SyPyCore.Sync() replacement (no SynthEyes needed).

SyPy3's own Sync() decodes each 4096-byte recv() chunk separately, so a UTF-8
character split across chunks raises UnicodeDecodeError and leaves the rest of
the reply in the socket (every later call then reads stale answers).
"""
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import bridge  # noqa: E402  (installs the fixes)
from SyPy3 import sypy  # noqa: E402

fails = []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(label)


def pair():
    a, b = socket.socketpair()
    a.settimeout(5)
    core = sypy.SyPyCore()
    core.conn_socket, core.conn_open = a, True
    return core, a, b


def serve(b, *replies):
    def run():
        for chunks in replies:
            b.recv(16)                      # the client's "\n" sync request
            for c in chunks:
                b.sendall(c)
                time.sleep(0.15)            # force separate recv() calls
    threading.Thread(target=run, daemon=True).start()


# 1. multi-byte character split across two TCP reads
msg = ('"%s" "2048×1080" 42 1.5 OK\n' % ("y" * 900)).encode()
cut = msg.index("×".encode()) + 1
core, a, b = pair()
serve(b, [msg[:cut], msg[cut:]], [b'"caf\x89" 7\n'], [b"5\n"])
n = core.Sync()
check("split UTF-8 character decodes", n == 5 and core.result[1] == "2048×1080", ascii(core.result[1:]))
check("numbers and idents still typed", core.result[2:] == [42, 1.5, "OK"], core.result[2:])
n = core.Sync()
check("non-UTF-8 (cp1252) byte does not raise", n == 2 and core.result[1] == 7, ascii(core.result))
n = core.Sync()
check("stream stays in step afterwards", core.result == [5], core.result)
check("Send and socket restored after parsing",
      core.Send.__func__ is bridge._send_fixed and core.conn_socket is a)

# 2. the original Sync really fails on the same input (documents the bug)
core2, a2, b2 = pair()
serve(b2, [msg[:cut], msg[cut:]])
try:
    bridge._original_sync(core2)
    check("original SyPy Sync fails on a split character (bug still present upstream)", False)
except UnicodeDecodeError:
    check("original SyPy Sync fails on a split character (bug still present upstream)", True)

# 3. a failed read closes the connection instead of leaving it desynced
core3, a3, b3 = pair()
a3.settimeout(0.3)
serve(b3, [b'"partial'])                    # never terminated
try:
    core3.Sync()
    check("timeout mid-reply raises", False)
except socket.timeout:
    check("timeout mid-reply raises", True)
check("timeout mid-reply closes the connection", core3.OK() is False)

# 4. EOF
core4, a4, b4 = pair()
serve(b4, [b"1 "])
threading.Timer(0.5, b4.close).start()
core4.Sync()
check("EOF marks the connection closed", core4.OK() is False)

print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
