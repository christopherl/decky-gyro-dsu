import asyncio
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

import decky

from dsu_client import DSU_PORT, DSUMotionClient, ProbeResult, probe_server
from dsu_services import (
    DSUService,
    PortOwner,
    discover_services,
    owned_ports,
    parse_service_id,
    read_service,
    run_systemctl,
    scope_arguments,
    udp_port_owners,
)


DEFAULT_PORT = DSU_PORT
MAX_EXTRA_PORTS = 8
START_WAIT_SECONDS = 3.0
START_POLL_SECONDS = 0.2
SETTINGS_FILE = "settings.json"


def decky_user() -> tuple[str, str]:
    user = getattr(decky, "DECKY_USER", None) or os.environ.get("DECKY_USER") or "deck"
    home = getattr(decky, "DECKY_USER_HOME", None) or os.environ.get(
        "DECKY_USER_HOME", f"/home/{user}"
    )
    return user, home


def validate_port(port: object) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Port must be a number between 1 and 65535")
    return port


def _owner_dict(owners: list[PortOwner]) -> dict | None:
    if not owners:
        return None
    owner = next((owner for owner in owners if owner.unit), owners[0])
    return asdict(owner)


def _service_dict(service: DSUService) -> dict:
    return {**asdict(service), "id": service.id}


class Overview:
    def __init__(
        self,
        services: list[DSUService],
        probes: list[ProbeResult],
        owners: dict[int, list[PortOwner]],
        extra_ports: list[int],
    ) -> None:
        self.services = services
        self.probes = probes
        self.owners = owners
        self.extra_ports = extra_ports

    @property
    def reachable_ports(self) -> set[int]:
        return {probe.port for probe in self.probes if probe.reachable}

    def find(self, service_id: str) -> DSUService:
        scope, name = parse_service_id(service_id)
        for service in self.services:
            if service.scope == scope and service.name == name:
                return service
        raise ValueError(f"{name} is not a detected DSU service")

    def as_dict(self) -> dict:
        listed = {DEFAULT_PORT, *self.extra_ports}
        ports = [
            {
                "port": probe.port,
                "reachable": probe.reachable,
                "controllers": probe.controllers,
                "default": probe.port == DEFAULT_PORT,
                "configured": probe.port in self.extra_ports,
                "owner": _owner_dict(self.owners.get(probe.port, [])),
                "error": probe.error,
            }
            for probe in self.probes
            if probe.port in listed or probe.reachable
        ]
        return {
            "defaultPort": DEFAULT_PORT,
            "extraPorts": self.extra_ports,
            "ports": ports,
            "services": [_service_dict(service) for service in self.services],
        }


async def build_overview(extra_ports: list[int]) -> Overview:
    user, home = decky_user()
    owners = await asyncio.to_thread(udp_port_owners)
    services = await discover_services(user, home)

    candidate_ports = {DEFAULT_PORT, *extra_ports}
    for service in services:
        candidate_ports.update(service.ports)
        if service.active:
            candidate_ports.update(owned_ports(owners, service.scope, service.name))
    probes = list(await asyncio.gather(*(probe_server(port) for port in sorted(candidate_ports))))
    reachable = {probe.port for probe in probes if probe.reachable}

    # A DSU server may run from a unit file without any DSU marker; the port
    # owner reveals it once it answers.
    known = {(service.scope, service.name) for service in services}
    for port in sorted(reachable):
        for owner in owners.get(port, []):
            unit = (owner.scope, owner.unit)
            if owner.unit and owner.scope and unit not in known:
                known.add(unit)
                try:
                    service = await read_service(owner.scope, owner.unit, user, "port")
                except Exception:
                    decky.logger.exception("Unable to read %s", owner.unit)
                    continue
                if service.installed:
                    services.append(service)

    for service in services:
        serving = owned_ports(owners, service.scope, service.name) & reachable
        service.ports = sorted(set(service.ports) | serving)
    services.sort(key=lambda service: (service.scope != "system", service.label.lower()))
    return Overview(services, probes, owners, extra_ports)


class Plugin:
    def __init__(self):
        self._motion_client: DSUMotionClient | None = None
        self._motion_task: asyncio.Task | None = None
        self._motion_port: int | None = None
        self._extra_ports: list[int] | None = None

    # Settings -----------------------------------------------------------

    def _settings_path(self) -> Path:
        directory = getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", None) or os.environ.get(
            "DECKY_PLUGIN_SETTINGS_DIR", "."
        )
        return Path(directory) / SETTINGS_FILE

    def _load_extra_ports(self) -> list[int]:
        if self._extra_ports is not None:
            return self._extra_ports
        ports: list[int] = []
        try:
            settings = json.loads(self._settings_path().read_text())
            for port in settings.get("ports", []):
                try:
                    port = validate_port(port)
                except ValueError:
                    continue
                if port != DEFAULT_PORT and port not in ports:
                    ports.append(port)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            decky.logger.exception("Unable to read plugin settings")
        self._extra_ports = sorted(ports)[:MAX_EXTRA_PORTS]
        return self._extra_ports

    def _save_extra_ports(self, ports: list[int]) -> None:
        path = self._settings_path()
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"ports": ports}, indent=2))
        os.replace(temporary, path)
        self._extra_ports = ports

    # Overview -----------------------------------------------------------

    async def _overview(self) -> Overview:
        return await build_overview(self._load_extra_ports())

    async def _respond(self, error: str | None = None) -> dict:
        try:
            result = (await self._overview()).as_dict()
        except Exception as overview_error:
            decky.logger.exception("Unable to build DSU overview")
            result = {
                "defaultPort": DEFAULT_PORT,
                "extraPorts": self._load_extra_ports(),
                "ports": [],
                "services": [],
            }
            error = error or str(overview_error)
        result["error"] = error
        return result

    async def get_overview(self) -> dict:
        return await self._respond()

    async def add_port(self, port: int) -> dict:
        try:
            port = validate_port(port)
            ports = self._load_extra_ports()
            if port == DEFAULT_PORT or port in ports:
                return await self._respond()
            if len(ports) >= MAX_EXTRA_PORTS:
                raise ValueError(f"At most {MAX_EXTRA_PORTS} additional ports are supported")
            self._save_extra_ports(sorted([*ports, port]))
        except (ValueError, OSError) as error:
            return await self._respond(str(error))
        return await self._respond()

    async def remove_port(self, port: int) -> dict:
        try:
            port = validate_port(port)
            self._save_extra_ports([p for p in self._load_extra_ports() if p != port])
        except (ValueError, OSError) as error:
            return await self._respond(str(error))
        return await self._respond()

    # Service control ----------------------------------------------------

    async def set_service_running(self, service_id: str, running: bool) -> dict:
        if not isinstance(running, bool):
            return await self._respond("running must be a boolean")
        try:
            overview = await self._overview()
            service = overview.find(service_id)
            if running and service.executable_missing:
                raise ValueError(
                    f"{service.label} cannot start: {service.executable} no longer exists "
                    "(a SteamOS update removes programs installed outside /home)"
                )
            if running:
                for port in service.ports:
                    others = [
                        owner for owner in overview.owners.get(port, [])
                        if (owner.scope, owner.unit) != (service.scope, service.name)
                    ]
                    if others:
                        holder = others[0].unit or others[0].process
                        raise ValueError(f"Port {port} is already used by {holder}")
        except ValueError as error:
            return await self._respond(str(error))

        user, _ = decky_user()
        action = "start" if running else "stop"
        code, _, error = await run_systemctl(
            *scope_arguments(service.scope, user), action, service.name
        )
        if code != 0:
            message = error or f"systemctl {action} failed with exit code {code}"
            decky.logger.error("Unable to %s %s: %s", action, service.name, message)
            return await self._respond(message)

        if running:
            await self._wait_for_ports(service.ports)
        elif self._motion_port in service.ports:
            await self.stop_motion_stream()
        return await self._respond()

    async def _wait_for_ports(self, ports: list[int]) -> None:
        """Give a freshly started server a moment to bind its socket."""
        if not ports:
            await asyncio.sleep(START_POLL_SECONDS)
            return
        deadline = time.monotonic() + START_WAIT_SECONDS
        while time.monotonic() < deadline:
            probes = await asyncio.gather(*(probe_server(port) for port in ports))
            if all(probe.reachable for probe in probes):
                return
            await asyncio.sleep(START_POLL_SECONDS)

    async def set_service_autostart(self, service_id: str, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            return await self._respond("enabled must be a boolean")
        try:
            service = (await self._overview()).find(service_id)
        except ValueError as error:
            return await self._respond(str(error))
        if not service.autostart_supported:
            return await self._respond(
                f"Autostart cannot be changed for {service.name} ({service.unit_file_state})"
            )

        user, _ = decky_user()
        action = "enable" if enabled else "disable"
        code, _, error = await run_systemctl(
            *scope_arguments(service.scope, user), action, service.name
        )
        if code != 0:
            message = error or f"systemctl {action} failed with exit code {code}"
            decky.logger.error("Unable to %s %s: %s", action, service.name, message)
            return await self._respond(message)
        return await self._respond()

    # Live motion --------------------------------------------------------

    async def start_motion_stream(self, port: int = DEFAULT_PORT) -> dict:
        try:
            port = validate_port(port)
        except ValueError as error:
            return {"started": False, "error": str(error)}
        if self._motion_task is not None and not self._motion_task.done():
            if self._motion_port == port:
                return {"started": True, "port": port}
            await self.stop_motion_stream()
        if not (await probe_server(port)).reachable:
            return {"started": False, "error": f"No DSU server responds on port {port}"}

        self._motion_client = DSUMotionClient(decky.emit, port=port)
        self._motion_port = port
        self._motion_task = asyncio.create_task(self._run_motion_stream())
        return {"started": True, "port": port}

    async def _run_motion_stream(self) -> None:
        try:
            await self._motion_client.run()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            decky.logger.exception("DSU motion stream failed")
            await decky.emit(
                "motion_connection", {"connected": False, "error": str(error)}
            )

    async def stop_motion_stream(self) -> dict:
        if self._motion_client is not None:
            self._motion_client.close()
        if self._motion_task is not None:
            self._motion_task.cancel()
            try:
                await self._motion_task
            except asyncio.CancelledError:
                pass
        self._motion_client = None
        self._motion_task = None
        self._motion_port = None
        return {"started": False}

    async def recenter_motion(self) -> None:
        if self._motion_client is not None:
            self._motion_client.recenter()

    async def _main(self):
        decky.logger.info("DSU server manager loaded")

    async def _unload(self):
        await self.stop_motion_stream()
        decky.logger.info("DSU server manager unloaded")
