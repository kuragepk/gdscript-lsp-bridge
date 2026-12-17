#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""gdscript-lsp bridge -- Claude Code speaks LSP on stdio, Godot only on TCP. Relay the bytes.

Godot serves GDScript's language server from the editor, over TCP. Claude Code starts language servers as
stdio processes. This script sits between them and copies bytes both ways; LSP frames pass through untouched.

Which Godot:
  --port N        attach to an editor that already listens on N (an open editor uses 6005). Nothing is started.
  (default)       a headless editor of the project found from the working directory, on a port of its own
                  (6100 + crc32 of the project path % 800). If that port already answers, it is shared.
                  The headless editor is a child in a Windows job that closes with this process, so it never
                  outlives the bridge, even if the bridge is killed.

Godot: --godot PATH, else the environment variable GODOT_BIN, else `godot` on PATH.
Only the standard library is used. Nothing leaves 127.0.0.1.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import threading
import time
import zlib

HOST = "127.0.0.1"
START_WAIT_SEC = 90  # a first import of a project takes a while on a hard disk


def log(*args) -> None:
    print("gdscript-lsp:", *args, file=sys.stderr, flush=True)


def project_root(start: pathlib.Path) -> pathlib.Path | None:
    for d in (start, *start.parents):
        if (d / "project.godot").is_file():
            return d
    return None


def port_for(project: pathlib.Path) -> int:
    key = str(project.resolve()).replace("\\", "/").lower().encode("utf-8")
    return 6100 + zlib.crc32(key) % 800


def connect(port: int, timeout: float = 1.0) -> socket.socket | None:
    try:
        return socket.create_connection((HOST, port), timeout=timeout)
    except OSError:
        return None


def kill_with_me(proc: subprocess.Popen) -> object | None:
    """Put the child in a job that kills it when our last handle closes (process exit included). Windows only."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
    handle = k32.OpenProcess(0x0101, False, proc.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    if not handle or not k32.AssignProcessToJobObject(job, handle):
        log("could not tie Godot to the bridge; it is stopped on a normal exit only")
    return job  # keep the handle alive for as long as we run


def start_godot(godot: str, project: pathlib.Path, port: int) -> subprocess.Popen:
    # Output goes to DEVNULL, never a pipe: a pipe nobody reads fills up and stalls Godot.
    return subprocess.Popen([godot, "--headless", "--editor", "--lsp-port", str(port), "--path", str(project)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def wait_for(port: int, proc: subprocess.Popen | None, limit: float = START_WAIT_SEC,
             sleep=time.sleep, now=time.monotonic) -> socket.socket | None:
    end = now() + limit
    while now() < end:
        s = connect(port)
        if s:
            return s
        if proc is not None and proc.poll() is not None:
            log(f"Godot exited with {proc.returncode} before it listened on {port}")
            return None
        sleep(0.5)
    return None


def pump(src, dst_send, done: threading.Event) -> None:
    try:
        while True:
            chunk = src(65536)
            if not chunk:
                break
            dst_send(chunk)
    except OSError:
        pass
    finally:
        done.set()


def relay(sock: socket.socket, stdin, stdout) -> None:
    """Copy stdin to the socket and the socket to stdout until either side closes."""
    sock.settimeout(None)
    done = threading.Event()

    def to_stdout(b: bytes) -> None:
        stdout.write(b)
        stdout.flush()

    threading.Thread(target=pump, args=(stdin.read1 if hasattr(stdin, "read1") else stdin.read, sock.sendall, done),
                     daemon=True).start()
    threading.Thread(target=pump, args=(sock.recv, to_stdout, done), daemon=True).start()
    done.wait()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, help="attach to an editor already listening here; start nothing")
    ap.add_argument("--godot", default=os.environ.get("GODOT_BIN") or shutil.which("godot") or "godot")
    ap.add_argument("--project", type=pathlib.Path, help="default: the nearest project.godot upwards")
    a = ap.parse_args(argv)

    proc, job = None, None
    if a.port:
        sock = wait_for(a.port, None, limit=5)
        if not sock:
            log(f"nothing listens on {a.port}; open the project in the Godot editor, or drop --port")
            return 2
    else:
        project = a.project or project_root(pathlib.Path.cwd())
        if not project:
            log("no project.godot here or above; nothing to serve")
            return 2
        port = port_for(project)
        sock = connect(port)
        if not sock:
            if not pathlib.Path(a.godot).is_file():
                log(f"Godot not found at {a.godot}; set GODOT_BIN")
                return 2
            proc = start_godot(a.godot, project, port)
            job = kill_with_me(proc)
            sock = wait_for(port, proc)
            if not sock:
                log(f"no language server on {port} after {START_WAIT_SEC} s")
                proc.kill()
                return 3
        log(f"serving {project} on {port}" + (" (started a headless editor)" if proc else " (shared)"))
    try:
        relay(sock, sys.stdin.buffer, sys.stdout.buffer)
    finally:
        sock.close()
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        del job
    return 0


if __name__ == "__main__":
    sys.exit(main())
