import os
from pathlib import Path
import socket
import sys
import tempfile
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright
import pymysql

import run


MYSQL_BIN = Path(os.environ.get("S1_TEST_MYSQL_BIN", "C:/Program Files/MySQL/MySQL Server 8.4/bin"))


class SafetyTests(unittest.TestCase):
    def stack(self):
        work = Path(tempfile.mkdtemp(prefix="mednexus-s1-test-"))
        stack = run.Stack(SimpleNamespace(mysql_bin=MYSQL_BIN), work, None)
        self.addCleanup(stack.clean)
        return stack

    def scratch(self):
        temp = tempfile.TemporaryDirectory(prefix="mednexus-s1-test-")
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_ready_rejects_foreign_listener_without_probing_it(self):
        stack = self.stack()
        owned = stack.start("sleeper", [sys.executable, "-c", "import time; time.sleep(60)"])
        with socket.socket() as foreign:
            foreign.bind((run.HOST, 0))
            foreign.listen()
            port = foreign.getsockname()[1]
            health = Mock(return_value=True)
            with self.assertRaisesRegex(run.SmokeFailure, "Unexpected listener"):
                stack.ready(owned, "test", (port,), health)
            health.assert_not_called()
            owned.stop()
            with socket.create_connection((run.HOST, port), timeout=2):
                pass

    def test_qdrant_relay_blocks_replacement_after_readiness(self):
        stack = self.stack()
        worker = (
            "import socket, time; from pathlib import Path; "
            "s=socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
            "Path('port.tmp').write_text(str(s.getsockname()[1])); Path('port.tmp').replace('port'); "
            "c,_=s.accept(); c.sendall(c.recv(4096)); c.recv(1); s.close(); c.close(); time.sleep(60)"
        )
        python = Path(sys.base_prefix) / "python.exe"
        owned = stack.start("test Qdrant", [python, "-c", worker])
        port_file = stack.work / "port"
        deadline = monotonic() + 5
        while not port_file.exists() and monotonic() < deadline:
            sleep(0.05)
        upstream = (run.HOST, int(port_file.read_text()))
        relay = stack.qdrant_relay = run.QdrantRelay(upstream, owned)
        stack.ready(owned, "test Qdrant", (upstream[1],), lambda: True)
        with socket.create_connection(relay.server_address, timeout=3) as client:
            client.sendall(b"x")
            self.assertEqual(client.recv(1), b"x")
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(1), b"")
        with socket.socket() as competing_relay:
            competing_relay.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                competing_relay.bind(relay.server_address)
        with socket.socket() as replacement:
            replacement.bind(upstream)
            replacement.listen()
            replacement.settimeout(3)
            for exited in (False, True):
                with self.subTest(exited=exited):
                    if exited:
                        owned.stop()
                    self.assertEqual(owned.poll() is not None, exited)
                    with socket.create_connection(relay.server_address, timeout=3) as client:
                        client.sendall(b"PUT /collections/s1_smoke HTTP/1.1\r\n\r\n")
                        peer, _ = replacement.accept()
                        with peer:
                            peer.settimeout(3)
                            self.assertEqual(peer.recv(4096), b"")

    def test_failed_outage_restores_python_before_recovery(self):
        stack = Mock()
        stack.start_rust.return_value = rust = Mock()
        initial_python, new_python = Mock(), Mock()
        stack.python = initial_python

        def restart():
            stack.python = new_python

        def check_running():
            if stack.python is initial_python:
                initial_python.stop.assert_not_called()

        def recover(live_stack, page, process, candidates):
            stack.start_python.assert_called_once()
            self.assertIs(live_stack.python, new_python)
            self.assertIs(process, rust)

        stack.start_python.side_effect = restart
        stack.check_running.side_effect = check_running
        data = {"1": {"QUESTION": "test"}}
        with (patch.object(run, "submit", side_effect=run.SmokeFailure("test skips initial import")),
              patch.object(run, "upstream_probe"), patch.object(run, "wait_for_ports_to_close"),
              patch.object(run, "search", return_value=(200, {}, 0)),
              patch.object(run, "recovery", side_effect=recover) as recovery,
              patch("builtins.print") as report):
            with self.assertRaisesRegex(run.SmokeFailure, r"Acceptance incomplete: .*Python outage$"):
                run.checks(stack, Mock(), data, initial_python)
            initial_python.stop.assert_called_once()
            recovery.assert_called_once()
            report.assert_any_call("FAIL Python outage: Expected 502 ai_unavailable")

    def test_failed_python_restore_does_not_mask_outage_failure(self):
        stack = Mock()
        stack.start_python.side_effect = TimeoutError
        with (patch.object(run, "wait_for_ports_to_close"),
              patch.object(run, "search", return_value=(200, {}, 0)), patch("builtins.print") as report):
            with self.assertRaisesRegex(run.SmokeFailure, "Expected 502 ai_unavailable"):
                run.outage(stack, Mock(), Mock(), "test")
            stack.start_python.assert_called_once()
            report.assert_any_call("FAIL cleanup (original failure preserved): TimeoutError")

    def test_datadir_mismatch_cannot_bootstrap_other_mysql(self):
        if not (MYSQL_BIN / "mysqld.exe").is_file():
            self.fail("Set S1_TEST_MYSQL_BIN to the MySQL 8.4 binary directory")
        with socket.socket() as port_probe:
            port_probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            port_probe.bind((run.HOST, 0))
            port = port_probe.getsockname()[1]
        with patch.object(run, "MYSQL", port):
            stack = self.stack()
            init = stack.start("test init", stack.mysql + ["--initialize-insecure"])
            self.assertEqual(init.wait(120), 0)
            mysql = stack.start("test MySQL", stack.mysql + ["--console"])

            def ready():
                with stack.database(root=True):
                    return True

            stack.ready(mysql, "test MySQL", (port,), ready)
            with patch.object(stack, "datadir", stack.work / "wrong-directory"):
                with self.assertRaisesRegex(run.SmokeFailure, "@@datadir"):
                    stack.bootstrap_mysql()
            with pymysql.connect(host=run.HOST, port=port, user="root", password="", connect_timeout=2) as db:
                with db.cursor() as cursor:
                    cursor.execute("SHOW DATABASES LIKE 'smoke'")
                    self.assertIsNone(cursor.fetchone())
                    cursor.execute("SELECT User FROM mysql.user WHERE User = 's1_smoke'")
                    self.assertIsNone(cursor.fetchone())

    def test_exited_launcher_and_failed_cleanup(self):
        stack = self.stack()
        worker = (
            "import socket, time; from pathlib import Path; "
            "s=socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
            "Path('port.tmp').write_text(str(s.getsockname()[1])); "
            "Path('port.tmp').replace('port'); time.sleep(60)"
        )
        launcher = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {worker!r}])"
        owned = stack.start("launcher", [sys.executable, "-c", launcher])
        self.assertEqual(owned.wait(5), 0)
        deadline = monotonic() + 5
        while not (stack.work / "port").exists() and monotonic() < deadline:
            sleep(0.05)
        port = int((stack.work / "port").read_text())
        self.assertTrue(run.owned_listeners(owned, (port,)))
        with patch.object(owned, "stop", side_effect=TimeoutError), patch("builtins.print") as report:
            with self.assertRaisesRegex(run.SmokeFailure, "original smoke failure"):
                with run.cleanup_after(stack.clean):
                    raise run.SmokeFailure("original smoke failure")
            report.assert_called_once()
            self.assertIn("retained", report.call_args.args[0])
            self.assertTrue((stack.work / "port").exists())
            self.assertTrue(run.owned_listeners(owned, (port,)))
        owned.stop()
        self.assertEqual(owned.active(), 0)
        run.wait_for_ports_to_close((port,))

    def test_dataset_rejects_different_bytes(self):
        dataset = self.scratch() / "pqa-l.json"
        dataset.write_text('{"21645374":{},' + ','.join(f'"{i}":{{}}' for i in range(999)) + '}')
        with self.assertRaisesRegex(run.SmokeFailure, "SHA-256"):
            run.load_dataset(dataset)

    def test_wait_for_interrupted_handles_late_status_button_and_timeout(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge")
            with run.cleanup_after(browser.close):
                page = browser.new_page()
                page.set_content('''<section aria-label="Ingest job"><h2>Job 42: running</h2></section>
                    <button hidden onclick="this.remove(); document.querySelector('h2').textContent =
                    'Job 42: interrupted'">Check status</button>''')
                section = page.get_by_role("region", name="Ingest job")
                with self.assertRaisesRegex(run.SmokeFailure, "Timed out"):
                    run.wait_for_interrupted(page, section, 42, timeout=0.2)
                page.evaluate("setTimeout(() => document.querySelector('button').hidden = false, 400)")
                run.wait_for_interrupted(page, section, 42, timeout=5)
                self.assertTrue(section.get_by_role("heading", name="Job 42: interrupted").is_visible())


if __name__ == "__main__":
    unittest.main()
