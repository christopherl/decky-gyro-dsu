import os
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import AsyncMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))
import dsu_services


class SystemctlTests(unittest.IsolatedAsyncioTestCase):
    async def test_systemctl_uses_absolute_noninteractive_command(self):
        completed = CompletedProcess([], 0, "loaded\n", "")
        with patch.object(dsu_services.subprocess, "run", return_value=completed) as run:
            result = await dsu_services.run_systemctl("show", "lgsdsu.service")

        self.assertEqual(result, (0, "loaded", ""))
        command = run.call_args.args[0]
        self.assertEqual(command[0], "/usr/bin/systemctl")
        self.assertIn("--no-pager", command)
        self.assertIn("--no-ask-password", command)

    async def test_systemctl_restores_library_path_outside_pyinstaller(self):
        completed = CompletedProcess([], 0, "loaded\n", "")
        environment = {
            "LD_LIBRARY_PATH": "/tmp/_MEI12345",
            "LD_LIBRARY_PATH_ORIG": "/usr/local/lib",
            "LD_PRELOAD": "/tmp/injected.so",
        }
        with (
            patch.dict(dsu_services.os.environ, environment, clear=True),
            patch.object(dsu_services.subprocess, "run", return_value=completed) as run,
        ):
            await dsu_services.run_systemctl("show", "lgsdsu.service")

        child_environment = run.call_args.kwargs["env"]
        self.assertEqual(child_environment["LD_LIBRARY_PATH"], "/usr/local/lib")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", child_environment)
        self.assertNotIn("LD_PRELOAD", child_environment)

    def test_user_scope_targets_decky_user_manager(self):
        self.assertEqual(dsu_services.scope_arguments("system", "deck"), ())
        self.assertEqual(
            dsu_services.scope_arguments("user", "deck"),
            ("--user", "--machine=deck@.host"),
        )

    def test_rejects_malformed_service_ids(self):
        self.assertEqual(
            dsu_services.parse_service_id("user:sdgyrodsu.service"),
            ("user", "sdgyrodsu.service"),
        )
        for service_id in (
            "lgsdsu.service",
            "root:lgsdsu.service",
            "system:lgsdsu",
            "system:a b.service",
            "system:--now.service; reboot",
            42,
        ):
            with self.assertRaises(ValueError):
                dsu_services.parse_service_id(service_id)


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.system = root / "system"
        self.home = root / "home"
        self.user = self.home / ".config/systemd/user"
        self.system.mkdir()
        self.user.mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def find(self):
        with (
            patch.object(dsu_services, "SYSTEM_UNIT_DIRS", (str(self.system),)),
            patch.object(dsu_services, "USER_UNIT_DIRS", ("{home}/.config/systemd/user",)),
        ):
            return dsu_services.find_unit_files(str(self.home))

    def test_finds_known_marked_and_user_services(self):
        (self.system / "lgsdsu.service").write_text("[Service]\nExecStart=/bin/true\n")
        (self.system / "motion.service").write_text("[Service]\nEnvironment=CEMUHOOK=1\n")
        (self.system / "other.service").write_text(
            "[Unit]\nConditionNeedsUpdate=/etc\n[Service]\nExecStart=/bin/true\n"
        )
        (self.user / "sdgyrodsu.service").write_text("[Service]\nExecStart=/bin/true\n")

        self.assertEqual(
            self.find(),
            [
                ("system", "lgsdsu.service"),
                ("system", "motion.service"),
                ("user", "sdgyrodsu.service"),
            ],
        )

    def test_skips_templates_aliases_and_masked_units(self):
        (self.system / "gyro-dsu@.service").write_text("[Service]\n")
        (self.system / "lgdsu.service").write_text("[Service]\nEnvironment=LGDSU_PORT=1\n")
        os.symlink(self.system / "lgdsu.service", self.system / "alias-dsu.service")
        os.symlink("/dev/null", self.system / "masked-dsu.service")

        self.assertEqual(self.find(), [("system", "lgdsu.service")])

    def test_extracts_ports_from_environment(self):
        self.assertEqual(
            dsu_services.ports_from_environment("LGDSU_PORT=26761 LGDSU_IP=127.0.0.1 PORT=99999"),
            [26761],
        )

    async def test_reads_service_state_from_systemctl(self):
        output = "\n".join(
            [
                "LoadState=loaded",
                "ActiveState=active",
                "SubState=running",
                "UnitFileState=enabled",
                "Description=LegionGoGyroDSU",
                "Environment=LGDSU_PORT=26760 LGDSU_IP=127.0.0.1",
            ]
        )
        systemctl = AsyncMock(return_value=(0, output, ""))
        with patch.object(dsu_services, "run_systemctl", systemctl):
            service = await dsu_services.read_service("user", "lgdsu.service", "deck")

        self.assertTrue(service.active)
        self.assertTrue(service.autostart)
        self.assertTrue(service.autostart_supported)
        self.assertEqual(service.ports, [26760])
        self.assertEqual(service.id, "user:lgdsu.service")
        self.assertEqual(systemctl.await_args.args[:4], ("--user", "--machine=deck@.host", "show", "lgdsu.service"))

    async def test_known_service_without_port_uses_dsu_default(self):
        output = "\n".join([
            "LoadState=loaded", "ActiveState=inactive", "UnitFileState=enabled",
            "Description=Legion Go 2 DSU motion server (lg2dsu)", "Environment=",
            "ExecStart={ path=/bin/true ; argv[]=/bin/true $LG2DSU_ARGS ; ignore_errors=no }",
        ])
        with patch.object(dsu_services, "run_systemctl", AsyncMock(return_value=(0, output, ""))):
            service = await dsu_services.read_service("user", "lg2dsu.service", "deck")

        self.assertEqual(service.label, "Legion Go 2 DSU (lg2dsu)")
        self.assertEqual(service.ports, [26760])
        self.assertEqual(service.executable, "/bin/true")
        self.assertFalse(service.executable_missing)
        self.assertIsNone(service.error)

    async def test_unknown_service_without_port_gets_none(self):
        output = "LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n"
        with patch.object(dsu_services, "run_systemctl", AsyncMock(return_value=(0, output, ""))):
            service = await dsu_services.read_service("system", "x-dsu.service", "deck")
        self.assertEqual(service.ports, [])

    async def test_reports_missing_executable(self):
        output = "\n".join([
            "LoadState=loaded", "ActiveState=failed", "UnitFileState=enabled",
            "Environment=LGDSU_PORT=26760",
            "ExecStart={ path=/LegionGoGyroDSU/LegionGoGyroDSU ; argv[]=/LegionGoGyroDSU/LegionGoGyroDSU ; "
            "ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }",
        ])
        with (
            patch.object(dsu_services, "run_systemctl", AsyncMock(return_value=(0, output, ""))),
            patch.object(dsu_services.os.path, "exists", return_value=False),
        ):
            service = await dsu_services.read_service("system", "lgdsu.service", "deck")

        self.assertTrue(service.executable_missing)
        self.assertEqual(service.error, "Program missing: /LegionGoGyroDSU/LegionGoGyroDSU")
        self.assertTrue(service.autostart_supported)

    async def test_static_units_do_not_support_autostart(self):
        output = "LoadState=loaded\nActiveState=inactive\nUnitFileState=static\n"
        with patch.object(dsu_services, "run_systemctl", AsyncMock(return_value=(0, output, ""))):
            service = await dsu_services.read_service("system", "x-dsu.service", "deck")

        self.assertFalse(service.autostart_supported)
        self.assertFalse(service.autostart)

    def test_maps_cgroup_to_system_and_user_units(self):
        cases = {
            "0::/system.slice/lgdsu.service\n": ("lgdsu.service", "system"),
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/sdgyrodsu.service\n": (
                "sdgyrodsu.service",
                "user",
            ),
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-konsole.scope\n": (
                None,
                None,
            ),
        }
        for cgroup, expected in cases.items():
            with patch.object(dsu_services.Path, "read_text", return_value=cgroup):
                self.assertEqual(dsu_services._unit_from_cgroup(1), expected)


if __name__ == "__main__":
    unittest.main()
