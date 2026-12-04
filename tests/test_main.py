import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))
sys.modules.setdefault("decky", SimpleNamespace(logger=Mock()))
plugin_module = importlib.import_module("main")

from dsu_client import ProbeResult
from dsu_services import DSUService, PortOwner


def make_service(name="lgsdsu.service", **overrides):
    values = dict(
        name=name,
        scope="system",
        label="LegionGoSGyroDSU",
        active=False,
        state="inactive",
        unit_file_state="enabled",
        autostart=True,
        autostart_supported=True,
        ports=[26760],
    )
    values.update(overrides)
    return DSUService(**values)


def make_overview(services, owners=None, reachable=()):
    probes = [ProbeResult(26760, 26760 in reachable, [0] if 26760 in reachable else [])]
    return plugin_module.Overview(services, probes, owners or {}, [])


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.settings = patch.object(
            plugin_module.decky, "DECKY_PLUGIN_SETTINGS_DIR", self.directory.name, create=True
        )
        self.settings.start()
        self.plugin = plugin_module.Plugin()

    def tearDown(self):
        self.settings.stop()
        self.directory.cleanup()

    def patch_overview(self, *overviews):
        return patch.object(
            plugin_module, "build_overview", AsyncMock(side_effect=list(overviews))
        )

    async def test_starts_only_a_discovered_service(self):
        service = make_service()
        systemctl = AsyncMock(return_value=(0, "", ""))
        with (
            self.patch_overview(make_overview([service]), make_overview([service], reachable={26760})),
            patch.object(plugin_module, "run_systemctl", systemctl),
            patch.object(self.plugin, "_wait_for_ports", AsyncMock()),
        ):
            result = await self.plugin.set_service_running("system:lgsdsu.service", True)

        self.assertIsNone(result["error"])
        systemctl.assert_awaited_once_with("start", "lgsdsu.service")

    async def test_refuses_service_that_was_not_discovered(self):
        systemctl = AsyncMock()
        with (
            self.patch_overview(make_overview([make_service()]), make_overview([])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_running("system:sshd.service", True)

        self.assertIn("not a detected DSU service", result["error"])
        systemctl.assert_not_awaited()

    async def test_refuses_start_when_port_is_taken_by_another_server(self):
        owners = {26760: [PortOwner(7, "LegionGoGyroDSU", "lgdsu.service", "system")]}
        systemctl = AsyncMock()
        with (
            self.patch_overview(make_overview([make_service()], owners), make_overview([])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_running("system:lgsdsu.service", True)

        self.assertEqual(result["error"], "Port 26760 is already used by lgdsu.service")
        systemctl.assert_not_awaited()

    async def test_refuses_start_when_program_is_missing(self):
        service = make_service(
            "lgdsu.service", label="LegionGoGyroDSU", state="failed",
            executable="/LegionGoGyroDSU/LegionGoGyroDSU", executable_missing=True,
        )
        systemctl = AsyncMock()
        with (
            self.patch_overview(make_overview([service]), make_overview([service])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_running("system:lgdsu.service", True)

        self.assertIn("/LegionGoGyroDSU/LegionGoGyroDSU no longer exists", result["error"])
        systemctl.assert_not_awaited()

    async def test_disables_autostart_of_service_whose_program_is_missing(self):
        service = make_service("lgdsu.service", executable_missing=True)
        systemctl = AsyncMock(return_value=(0, "", ""))
        with (
            self.patch_overview(make_overview([service]), make_overview([service])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_autostart("system:lgdsu.service", False)

        self.assertIsNone(result["error"])
        systemctl.assert_awaited_once_with("disable", "lgdsu.service")

    async def test_starts_lg2dsu_user_service(self):
        service = make_service("lg2dsu.service", scope="user", label="Legion Go 2 DSU (lg2dsu)")
        systemctl = AsyncMock(return_value=(0, "", ""))
        with (
            self.patch_overview(make_overview([service]), make_overview([service], reachable={26760})),
            patch.object(plugin_module, "run_systemctl", systemctl),
            patch.object(self.plugin, "_wait_for_ports", AsyncMock()),
        ):
            result = await self.plugin.set_service_running("user:lg2dsu.service", True)

        self.assertIsNone(result["error"])
        systemctl.assert_awaited_once_with("--user", "--machine=deck@.host", "start", "lg2dsu.service")

    async def test_lg2dsu_refuses_start_while_lgdsu_holds_the_port(self):
        service = make_service("lg2dsu.service", scope="user")
        owners = {26760: [PortOwner(7, "LegionGoGyroDSU", "lgdsu.service", "system")]}
        systemctl = AsyncMock()
        with (
            self.patch_overview(make_overview([service], owners), make_overview([service])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_running("user:lg2dsu.service", True)

        self.assertEqual(result["error"], "Port 26760 is already used by lgdsu.service")
        systemctl.assert_not_awaited()

    async def test_toggles_autostart_for_user_service(self):
        service = make_service("sdgyrodsu.service", scope="user")
        systemctl = AsyncMock(return_value=(0, "", ""))
        with (
            self.patch_overview(make_overview([service]), make_overview([service])),
            patch.object(plugin_module, "run_systemctl", systemctl),
            patch.object(plugin_module, "decky_user", return_value=("deck", "/home/deck")),
        ):
            result = await self.plugin.set_service_autostart("user:sdgyrodsu.service", False)

        self.assertIsNone(result["error"])
        systemctl.assert_awaited_once_with(
            "--user", "--machine=deck@.host", "disable", "sdgyrodsu.service"
        )

    async def test_rejects_autostart_for_static_unit(self):
        service = make_service(unit_file_state="static", autostart=False, autostart_supported=False)
        systemctl = AsyncMock()
        with (
            self.patch_overview(make_overview([service]), make_overview([service])),
            patch.object(plugin_module, "run_systemctl", systemctl),
        ):
            result = await self.plugin.set_service_autostart("system:lgsdsu.service", True)

        self.assertIn("static", result["error"])
        systemctl.assert_not_awaited()

    async def test_rejects_non_boolean_values(self):
        with self.patch_overview(make_overview([]), make_overview([])):
            running = await self.plugin.set_service_running("system:lgsdsu.service", "yes")
            autostart = await self.plugin.set_service_autostart("system:lgsdsu.service", 1)

        self.assertIn("boolean", running["error"])
        self.assertIn("boolean", autostart["error"])

    async def test_persists_additional_ports(self):
        with self.patch_overview(*[make_overview([])] * 4):
            await self.plugin.add_port(26761)
            await self.plugin.add_port(26760)
            invalid = await self.plugin.add_port(70000)
            await self.plugin.remove_port(26761)

        self.assertIn("between 1 and 65535", invalid["error"])
        settings = json.loads((Path(self.directory.name) / "settings.json").read_text())
        self.assertEqual(settings, {"ports": []})

    async def test_loads_valid_ports_from_settings(self):
        (Path(self.directory.name) / "settings.json").write_text(
            json.dumps({"ports": [26762, "x", 26760, 26761, 26762, 0]})
        )
        self.assertEqual(self.plugin._load_extra_ports(), [26761, 26762])

    async def test_motion_stream_requires_responding_port(self):
        with patch.object(
            plugin_module, "probe_server", AsyncMock(return_value=ProbeResult(26761, False, []))
        ):
            result = await self.plugin.start_motion_stream(26761)
        invalid = await self.plugin.start_motion_stream(True)

        self.assertFalse(result["started"])
        self.assertIn("26761", result["error"])
        self.assertFalse(invalid["started"])


if __name__ == "__main__":
    unittest.main()
