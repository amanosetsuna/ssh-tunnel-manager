"""Unit tests for SSH Tunnel Manager."""

from __future__ import annotations

import json
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ssh_tunnel_manager.command import (  # noqa: E402
    build_ssh_argv,
    format_bind_addr,
    format_mapping_summary,
    format_shell_command,
    resolve_browser_url,
)
from ssh_tunnel_manager.i18n import STRINGS, tr  # noqa: E402
from ssh_tunnel_manager.models import (  # noqa: E402
    AppSettings,
    ConfigStore,
    TunnelConfig,
    load_ssh_config_hosts,
    validate_config,
)
from ssh_tunnel_manager.runner import TunnelManager, TunnelState  # noqa: E402


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class I18nTests(unittest.TestCase):
    def test_en_and_zh_key_parity(self) -> None:
        self.assertEqual(set(STRINGS["en"].keys()), set(STRINGS["zh"].keys()))

    def test_formatting_helpers(self) -> None:
        self.assertEqual(tr("app_title", "en"), "SSH Tunnel Manager")
        self.assertEqual(tr("app_title", "zh"), "SSH 隧道管理器")
        self.assertIn("2 tunnels", tr("summary", "en", total=2, running=1))
        self.assertIn("2 条隧道", tr("summary", "zh", total=2, running=1))


class CommandBuilderTests(unittest.TestCase):
    def test_format_bind_addr_ipv6(self) -> None:
        self.assertEqual(format_bind_addr("127.0.0.1"), "127.0.0.1")
        self.assertEqual(format_bind_addr("::1"), "[::1]")
        self.assertEqual(format_bind_addr("[::1]"), "[::1]")
        self.assertEqual(format_bind_addr(""), "127.0.0.1")

    def test_local_forwarding_argv(self) -> None:
        cfg = TunnelConfig(
            name="web-panel",
            tunnel_type="local",
            ssh_host="198.51.100.10",
            ssh_port=2222,
            ssh_user="alice",
            key_path="/tmp/my key",
            local_bind_addr="127.0.0.1",
            local_port=8080,
            remote_host="127.0.0.1",
            remote_port=8080,
            compression=True,
            extra_args='-o "ProxyCommand=none"',
        )
        argv = build_ssh_argv(cfg)
        self.assertIn("-C", argv)
        self.assertEqual(argv[argv.index("-p") + 1], "2222")
        self.assertEqual(argv[argv.index("-i") + 1], "/tmp/my key")
        self.assertEqual(argv[argv.index("-L") + 1], "127.0.0.1:8080:127.0.0.1:8080")
        self.assertEqual(argv[-1], "alice@198.51.100.10")
        shell_cmd = format_shell_command(cfg)
        self.assertIn("'/tmp/my key'", shell_cmd)

    def test_remote_forwarding_argv(self) -> None:
        cfg = TunnelConfig(
            name="rev",
            tunnel_type="remote",
            ssh_host="example.com",
            ssh_user="bob",
            local_bind_addr="127.0.0.1",
            local_port=3000,
            remote_host="127.0.0.1",
            remote_port=8080,
        )
        argv = build_ssh_argv(cfg)
        self.assertNotIn("-p", argv)
        self.assertEqual(argv[argv.index("-R") + 1], "127.0.0.1:8080:127.0.0.1:3000")
        self.assertIn("Remote 127.0.0.1:8080 → Local 127.0.0.1:3000", format_mapping_summary(cfg, "en"))
        self.assertIn("远程 127.0.0.1:8080 → 本地 127.0.0.1:3000", format_mapping_summary(cfg, "zh"))
        self.assertIsNone(resolve_browser_url(cfg))

    def test_dynamic_socks5_argv(self) -> None:
        cfg = TunnelConfig(
            name="socks",
            tunnel_type="dynamic",
            ssh_host="198.51.100.20",
            ssh_user="alice",
            local_bind_addr="::1",
            local_port=1080,
        )
        argv = build_ssh_argv(cfg)
        self.assertEqual(argv[argv.index("-D") + 1], "[::1]:1080")
        self.assertEqual(format_mapping_summary(cfg, "en"), "SOCKS5 ::1:1080")
        self.assertIsNone(resolve_browser_url(cfg))

    def test_resolve_browser_url(self) -> None:
        cfg = TunnelConfig(
            name="web",
            tunnel_type="local",
            ssh_host="example.com",
            ssh_user="alice",
            local_bind_addr="0.0.0.0",
            local_port=9000,
        )
        self.assertEqual(resolve_browser_url(cfg), "http://127.0.0.1:9000")
        cfg.open_url = "https://127.0.0.1:9000"
        self.assertEqual(resolve_browser_url(cfg), "https://127.0.0.1:9000")


class ValidationAndStoreTests(unittest.TestCase):
    def test_validation_errors_localized(self) -> None:
        cfg = TunnelConfig(
            name=" ",
            tunnel_type="local",
            ssh_host="",
            ssh_user="",
            ssh_port=0,
            local_port=70000,
            remote_host="",
            remote_port=99999,
            extra_args='"unclosed',
        )
        errs_en = validate_config(cfg, lang="en")
        errs_zh = validate_config(cfg, lang="zh")
        self.assertGreaterEqual(len(errs_en), 7)
        self.assertEqual(len(errs_en), len(errs_zh))
        self.assertTrue(any("tunnel name" in e for e in errs_en))
        self.assertTrue(any("隧道名称" in e for e in errs_zh))

    def test_store_starts_empty_and_roundtrips_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "tunnels.json"
            store = ConfigStore(store_path)
            tunnels, _lang = store.load_data()
            self.assertEqual(tunnels, [])
            self.assertFalse(store_path.exists())

            custom = TunnelConfig(
                name="Dashboard",
                tunnel_type="local",
                ssh_host="198.51.100.10",
                ssh_user="alice",
                local_port=8080,
                remote_port=8080,
                auto_start=True,
            )
            store.save_data([custom], "en")
            mode = stat.S_IMODE(store_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

            loaded, loaded_lang = store.load_data()
            self.assertEqual(loaded_lang, "en")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].id, custom.id)
            self.assertEqual(loaded[0].local_port, 8080)
            self.assertTrue(loaded[0].auto_start)

    def test_store_backward_compatible_without_language_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "tunnels.json"
            payload = {
                "version": 1,
                "tunnels": [
                    {
                        "id": "abc123",
                        "name": "Legacy",
                        "ssh_host": "example.com",
                        "ssh_user": "bob",
                    }
                ],
            }
            store_path.write_text(json.dumps(payload), encoding="utf-8")
            store = ConfigStore(store_path)
            tunnels, lang = store.load_data()
            self.assertEqual(len(tunnels), 1)
            self.assertEqual(tunnels[0].id, "abc123")
            self.assertIn(lang, ("en", "zh"))

    def test_load_ssh_config_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config"
            cfg_path.write_text(
                "\n".join(
                    [
                        "Host *",
                        "    ServerAliveInterval 60",
                        "",
                        "Host demo-server",
                        "    HostName 198.51.100.42",
                        "    Port 2222",
                        "    User alice",
                        "    IdentityFile ~/.ssh/id_demo",
                        "",
                        "Host web-box *.internal",
                        "    HostName example.com",
                        "    User bob",
                    ]
                ),
                encoding="utf-8",
            )
            hosts = load_ssh_config_hosts(cfg_path)
            self.assertEqual(len(hosts), 2)
            self.assertEqual(hosts[0].ssh_host, "198.51.100.42")
            self.assertEqual(hosts[0].ssh_port, 2222)
            self.assertEqual(hosts[0].ssh_user, "alice")
            self.assertTrue(hosts[0].key_path.endswith("/.ssh/id_demo"))
            self.assertEqual(hosts[1].ssh_host, "example.com")
            self.assertEqual(hosts[1].ssh_port, 22)

    def test_app_settings_roundtrip_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_path = Path(tmpdir) / "custom-tunnels.json"
            with mock.patch.dict("os.environ", {"SSH_TUNNEL_MANAGER_CONFIG": str(custom_path)}):
                store = ConfigStore()
                self.assertEqual(store.path, custom_path)
                settings = AppSettings(
                    default_key_dir="/tmp/keys",
                    ssh_config_path="/tmp/ssh_config",
                )
                store.save_state([], "zh", settings)
                loaded_tunnels, loaded_lang, loaded_settings = store.load_state()
                self.assertEqual(loaded_tunnels, [])
                self.assertEqual(loaded_lang, "zh")
                self.assertEqual(loaded_settings.default_key_dir, "/tmp/keys")
                self.assertEqual(loaded_settings.ssh_config_path, "/tmp/ssh_config")
                # save_data preserves existing settings
                store.save_data([], "en")
                _t, lang2, settings2 = store.load_state()
                self.assertEqual(lang2, "en")
                self.assertEqual(settings2.default_key_dir, "/tmp/keys")


class RunnerLifecycleTests(unittest.TestCase):
    def test_local_tunnel_starts_probes_port_and_stops(self) -> None:
        port = _free_tcp_port()
        cfg = TunnelConfig(
            name="dummy",
            tunnel_type="local",
            ssh_host="127.0.0.1",
            ssh_user="tester",
            local_bind_addr="127.0.0.1",
            local_port=port,
            remote_host="127.0.0.1",
            remote_port=port,
            auto_reconnect=False,
        )

        dummy_argv = [
            sys.executable,
            "-c",
            (
                "import socket, time, signal, sys\n"
                "s = socket.socket()\n"
                "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                f"s.bind(('127.0.0.1', {port}))\n"
                "s.listen(5)\n"
                "print('tunnel listening', flush=True)\n"
                "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
                "while True:\n"
                "    time.sleep(0.2)\n"
            ),
        ]

        states: list[TunnelState] = []
        done_running = threading.Event()
        done_stopped = threading.Event()

        def on_state(_tid: str, state: TunnelState, _pid: int | None, _err: str) -> None:
            states.append(state)
            if state == TunnelState.RUNNING:
                done_running.set()
            elif state == TunnelState.STOPPED:
                done_stopped.set()

        mgr = TunnelManager(on_state_change=on_state, lang_getter=lambda: "en")
        with mock.patch("ssh_tunnel_manager.runner.build_ssh_argv", return_value=dummy_argv):
            mgr.start(cfg)
            self.assertTrue(done_running.wait(timeout=5.0), f"States observed: {states}")
            self.assertTrue(mgr.is_active(cfg.id))
            mgr.stop(cfg.id)
            self.assertTrue(done_stopped.wait(timeout=5.0), f"States observed: {states}")
            self.assertFalse(mgr.is_active(cfg.id))

        time.sleep(0.1)
        logs = mgr.get_logs(cfg.id)
        self.assertTrue(any("tunnel listening" in line for line in logs), logs)
        self.assertTrue(any("Tunnel established" in line for line in logs), logs)

    def test_error_state_without_reconnect(self) -> None:
        port = _free_tcp_port()
        cfg = TunnelConfig(
            name="fail",
            tunnel_type="local",
            ssh_host="127.0.0.1",
            ssh_user="tester",
            local_port=port,
            remote_port=port,
            auto_reconnect=False,
        )
        fail_argv = [
            sys.executable,
            "-c",
            "import sys; print('auth failed', flush=True); sys.exit(255)",
        ]
        done_error = threading.Event()
        observed: list[tuple[TunnelState, str]] = []

        def on_state(_tid: str, state: TunnelState, _pid: int | None, err: str) -> None:
            observed.append((state, err))
            if state == TunnelState.ERROR:
                done_error.set()

        mgr = TunnelManager(on_state_change=on_state, lang_getter=lambda: "zh")
        with mock.patch("ssh_tunnel_manager.runner.build_ssh_argv", return_value=fail_argv):
            mgr.start(cfg)
            self.assertTrue(done_error.wait(timeout=5.0), f"Observed: {observed}")
        self.assertTrue(any("auth failed" in line for line in mgr.get_logs(cfg.id)))
        self.assertTrue(any("意外退出" in line for line in mgr.get_logs(cfg.id)))


if __name__ == "__main__":
    unittest.main()
