# SPDX-License-Identifier: Apache-2.0
"""Tests for gdscript_lsp_bridge.py (no Godot is started)."""
import importlib.util
import io
import pathlib
import socket
import threading

BRIDGE = pathlib.Path(__file__).parents[1] / "gdscript_lsp_bridge.py"
spec = importlib.util.spec_from_file_location("gdscript_lsp_bridge", BRIDGE)
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)


def test_the_project_is_found_upwards(tmp_path):
    (tmp_path / "project.godot").write_text("config_version=5\n")
    deep = tmp_path / "gd" / "ui"
    deep.mkdir(parents=True)
    assert br.project_root(deep) == tmp_path


def test_no_project_means_none(tmp_path):
    assert br.project_root(tmp_path) is None or (br.project_root(tmp_path) / "project.godot").is_file()


def test_the_port_is_stable_in_range_and_ignores_case_and_slashes(tmp_path):
    p = br.port_for(tmp_path)
    assert 6100 <= p < 6900
    assert p == br.port_for(pathlib.Path(str(tmp_path).upper())) == br.port_for(pathlib.Path(str(tmp_path) + "/"))


def test_a_silent_port_is_not_waited_for_ever():
    ticks = iter(range(100))
    assert br.wait_for(1, None, limit=3, sleep=lambda s: None, now=lambda: next(ticks)) is None


def listener():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    return server


class OpenStdin:
    """Gives one frame, then blocks like a stdin nobody closes."""

    def __init__(self, frame: bytes):
        self.frame, self.forever = frame, threading.Event()

    def read1(self, n=-1):
        if self.frame:
            out, self.frame = self.frame, b""
            return out
        self.forever.wait()
        return b""


def test_bytes_pass_both_ways_untouched_and_a_closed_server_ends_the_relay():
    server, seen = listener(), []
    reply = b"Content-Length: 2\r\n\r\n{}"

    def godot():
        conn, _ = server.accept()
        seen.append(conn.recv(65536))
        conn.sendall(reply)
        conn.close()

    threading.Thread(target=godot, daemon=True).start()
    sock = socket.create_connection(server.getsockname())
    frame = b'Content-Length: 17\r\n\r\n{"jsonrpc":"2.0"}'
    out = io.BytesIO()
    br.relay(sock, OpenStdin(frame), out)
    sock.close()
    assert seen == [frame]
    assert out.getvalue() == reply


def test_a_closed_stdin_ends_the_relay_while_the_server_stays_silent():
    server, accepted = listener(), []
    threading.Thread(target=lambda: accepted.append(server.accept()), daemon=True).start()
    sock = socket.create_connection(server.getsockname())
    br.relay(sock, io.BytesIO(b""), io.BytesIO())
    sock.close()
