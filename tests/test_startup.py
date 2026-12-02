# ============================================================
# 启动期端口守卫测试
# 覆盖：端口预检、旧实例识别、安全接管、PID 记录、进程结束
# 运行：python -m unittest discover -s tests -v
# ============================================================
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

PACKAGE_DIR = Path(__file__).resolve().parents[1]

# 指标文件重定向到临时目录，避免测试污染 data/gaps.jsonl 与 data/feedback.jsonl
import os as _metrics_os
import tempfile as _metrics_tmp
_metrics_os.environ.setdefault(
    "KB_METRICS_DIR", _metrics_tmp.mkdtemp(prefix="kb-metrics-")
)
sys.path.insert(0, str(PACKAGE_DIR))

import api  # noqa: E402
from api import (  # noqa: E402
    EXIT_ALREADY_RUNNING,
    EXIT_OK,
    EXIT_PORT_CONFLICT,
    SERVICE_ID,
    clear_pid_record,
    create_server,
    pid_alive,
    port_in_use,
    probe_instance,
    read_pid_record,
    resolve_startup_conflict,
    terminate_pid,
    wait_port_free,
    write_pid_record,
)
from service import CustomerService  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class PortGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.servers: list[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def _start_customer_service(self, port: int = 0) -> ThreadingHTTPServer:
        kb_path = self.tmp_path / "faq.json"
        if not kb_path.exists():
            shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", kb_path)
        service = CustomerService(
            kb_path=kb_path,
            config_path=self.tmp_path / "config.json",
            ticket_path=self.tmp_path / "tickets.jsonl",
        )
        server = create_server("127.0.0.1", port, service, admin_password="pw")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return server

    # ---- 基础探测 -------------------------------------------------
    def test_port_in_use_marks_free_and_busy(self) -> None:
        port = _free_port()
        self.assertFalse(port_in_use("127.0.0.1", port))
        server = self._start_customer_service(port)
        self.assertTrue(port_in_use("127.0.0.1", server.server_address[1]))

    def test_health_exposes_service_identity(self) -> None:
        server = self._start_customer_service()
        port = server.server_address[1]
        payload = probe_instance("127.0.0.1", port)
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["service"], SERVICE_ID)
        self.assertEqual(payload["status"], "ok")
        self.assertIn("pid", payload)

    def test_probe_rejects_foreign_http_server(self) -> None:
        handler = lambda *a, **kw: SimpleHTTPRequestHandler(*a, directory=str(self.tmp_path), **kw)  # noqa: E731
        foreign = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=foreign.serve_forever, daemon=True).start()
        self.servers.append(foreign)
        self.assertIsNone(probe_instance("127.0.0.1", foreign.server_address[1]))

    # ---- 冲突决策 -------------------------------------------------
    def test_second_launch_reports_already_running(self) -> None:
        """重复执行启动命令：不得静默退出，须返回明确退出码与提示。"""
        server = self._start_customer_service()
        port = server.server_address[1]
        can_start, message, code = resolve_startup_conflict("127.0.0.1", port, force=False)
        self.assertFalse(can_start)
        self.assertEqual(code, EXIT_ALREADY_RUNNING)
        self.assertIn("已在运行", message)
        self.assertIn(str(port), message)
        self.assertIn("--force", message)

    def test_force_restarts_old_instance(self) -> None:
        """--force 时接管端口：先结束旧实例，再允许新实例启动。"""
        server = self._start_customer_service()
        port = server.server_address[1]
        with mock.patch.object(api, "read_pid_record", return_value={"pid": 4242, "port": port}), \
                mock.patch.object(api, "pid_alive", return_value=True), \
                mock.patch.object(api, "terminate_pid", return_value=True) as killed, \
                mock.patch.object(api, "wait_port_free", return_value=True):
            can_start, _message, code = resolve_startup_conflict("127.0.0.1", port, force=True)
        self.assertTrue(can_start)
        self.assertEqual(code, EXIT_OK)
        killed.assert_called_once_with(4242)

    def test_force_refuses_when_pid_unknown(self) -> None:
        """健康探针确认是本服务但拿不到活着的 PID 时，不得盲目接管。"""
        server = self._start_customer_service()
        port = server.server_address[1]
        with mock.patch.object(api, "read_pid_record", return_value=None), \
                mock.patch.object(api, "pid_alive", return_value=False):
            can_start, message, code = resolve_startup_conflict("127.0.0.1", port, force=True)
        self.assertFalse(can_start)
        self.assertEqual(code, EXIT_PORT_CONFLICT)
        self.assertIn("手动结束", message)

    def test_foreign_occupant_is_never_killed(self) -> None:
        """端口被其他程序占用时只报错，不结束对方进程。"""
        port = _free_port()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(5)
        self.addCleanup(sock.close)
        with mock.patch.object(api, "terminate_pid") as killer:
            can_start, message, code = resolve_startup_conflict("127.0.0.1", port, force=True)
        self.assertFalse(can_start)
        self.assertEqual(code, EXIT_PORT_CONFLICT)
        self.assertIn("其他程序", message)
        killer.assert_not_called()

    def test_free_port_allows_start(self) -> None:
        can_start, message, code = resolve_startup_conflict("127.0.0.1", _free_port(), force=False)
        self.assertTrue(can_start)
        self.assertEqual(message, "")
        self.assertEqual(code, EXIT_OK)

    # ---- PID 记录与进程管理 ---------------------------------------
    def test_pid_record_roundtrip_and_ownership(self) -> None:
        record_path = self.tmp_path / "server.pid"
        self.assertIsNone(read_pid_record(record_path))
        self.assertTrue(write_pid_record({"pid": 111, "port": 8765}, record_path))
        self.assertEqual(read_pid_record(record_path)["port"], 8765)
        clear_pid_record(222, record_path)  # 非本进程，不应删除
        self.assertIsNotNone(read_pid_record(record_path))
        clear_pid_record(111, record_path)
        self.assertIsNone(read_pid_record(record_path))

    def test_pid_alive_detects_self_and_missing(self) -> None:
        self.assertTrue(pid_alive(__import__("os").getpid()))
        self.assertFalse(pid_alive(0))
        self.assertFalse(pid_alive(999_999))

    def test_terminate_pid_ends_real_process(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        try:
            deadline = time.time() + 5
            while time.time() < deadline and not pid_alive(proc.pid):
                time.sleep(0.05)
            self.assertTrue(pid_alive(proc.pid))
            self.assertTrue(terminate_pid(proc.pid))
            self.assertFalse(pid_alive(proc.pid))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

    def test_wait_port_free_after_release(self) -> None:
        port = _free_port()
        server = self._start_customer_service(port)
        self.assertTrue(port_in_use("127.0.0.1", port))
        server.shutdown()
        server.server_close()
        self.servers.remove(server)
        self.assertTrue(wait_port_free("127.0.0.1", port, timeout=5))


if __name__ == "__main__":
    unittest.main()
