"""Discovery and control of systemd services that provide a DSU server.

Services are found by scanning installed unit files for DSU markers and by
mapping the processes that own the probed UDP ports back to their systemd
units.  Control operations only ever target units returned by discovery, so
the frontend cannot make the root backend touch an arbitrary unit.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


SYSTEMCTL_PATH = "/usr/bin/systemctl"
COMMAND_TIMEOUT_SECONDS = 10

SYSTEM_UNIT_DIRS = (
    "/etc/systemd/system",
    "/usr/local/lib/systemd/system",
    "/usr/lib/systemd/system",
)
USER_UNIT_DIRS = (
    "{home}/.config/systemd/user",
    "/etc/systemd/user",
    "/usr/local/lib/systemd/user",
    "/usr/lib/systemd/user",
)

# Projects whose service names do not need a content match to be recognized.
KNOWN_SERVICES = {
    "lgsdsu.service": "LegionGoSGyroDSU",
    "lgdsu.service": "LegionGoGyroDSU",
    "lg2dsu.service": "Legion Go 2 DSU (lg2dsu)",
    "sdgyrodsu.service": "SteamDeckGyroDSU",
}

# All of these listen on the DSU default port unless their unit sets another one.
KNOWN_SERVICE_PORT = 26760

UNIT_NAME = re.compile(r"^[A-Za-z0-9:_.\\-]+\.service$")
# Case-sensitive on purpose: "ConditionNeedsUpdate" must not count as "dsu".
DSU_MARKER = re.compile(r"DSU|dsu|(?i:cemuhook)")
EXEC_PATH = re.compile(r"\bpath=([^ ;]+)")
PORT_VARIABLE = re.compile(r"(?:^|\s)[A-Za-z0-9_]*PORT=(\d{1,5})(?=\s|$)")
MAX_UNIT_FILE_BYTES = 64 * 1024
AUTOSTART_STATES = {"enabled", "disabled"}
SCOPES = ("system", "user")


@dataclass
class PortOwner:
    pid: int
    process: str
    unit: str | None = None
    scope: str | None = None


@dataclass
class DSUService:
    name: str
    scope: str
    label: str
    installed: bool = True
    active: bool = False
    state: str = "unknown"
    autostart: bool = False
    autostart_supported: bool = False
    unit_file_state: str = "unknown"
    ports: list[int] = field(default_factory=list)
    detected_by: str = "unit-file"
    error: str | None = None
    executable: str | None = None
    executable_missing: bool = False

    @property
    def id(self) -> str:
        return f"{self.scope}:{self.name}"


def _child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    original_library_path = environment.pop("LD_LIBRARY_PATH_ORIG", None)
    if original_library_path is None:
        environment.pop("LD_LIBRARY_PATH", None)
    else:
        environment["LD_LIBRARY_PATH"] = original_library_path
    environment.pop("LD_PRELOAD", None)
    return environment


async def run_systemctl(*arguments: str) -> tuple[int, str, str]:
    """Run systemctl outside Decky's event loop and return its result."""
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [SYSTEMCTL_PATH, "--no-pager", "--no-ask-password", *arguments],
            capture_output=True,
            text=True,
            env=_child_environment(),
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("systemctl timed out") from None

    return (
        result.returncode,
        result.stdout.strip(),
        result.stderr.strip(),
    )


def scope_arguments(scope: str, user: str) -> tuple[str, ...]:
    if scope == "system":
        return ()
    if scope == "user":
        return ("--user", f"--machine={user}@.host")
    raise ValueError(f"Unknown systemd scope: {scope}")


def parse_service_id(service_id: object) -> tuple[str, str]:
    if not isinstance(service_id, str) or ":" not in service_id:
        raise ValueError("Invalid service id")
    scope, name = service_id.split(":", 1)
    if scope not in SCOPES or not UNIT_NAME.match(name):
        raise ValueError("Invalid service id")
    return scope, name


def ports_from_environment(environment: str) -> list[int]:
    ports = {int(match) for match in PORT_VARIABLE.findall(environment)}
    return sorted(port for port in ports if 1 <= port <= 65535)


def executable_from_exec_start(exec_start: str) -> str | None:
    """The program of the first ExecStart= command, as `systemctl show` prints it."""
    match = EXEC_PATH.search(exec_start)
    return match.group(1) if match else None


def _is_dsu_unit(name: str, path: Path) -> bool:
    if name in KNOWN_SERVICES or "dsu" in name.lower():
        return True
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as unit_file:
            return bool(DSU_MARKER.search(unit_file.read(MAX_UNIT_FILE_BYTES)))
    except OSError:
        return False


def find_unit_files(user_home: str) -> list[tuple[str, str]]:
    """Return (scope, unit name) pairs for installed DSU-like unit files."""
    found: list[tuple[str, str]] = []
    directories = [("system", directory) for directory in SYSTEM_UNIT_DIRS] + [
        ("user", directory.format(home=user_home)) for directory in USER_UNIT_DIRS
    ]
    seen: set[tuple[str, str]] = set()
    for scope, directory in directories:
        try:
            entries = sorted(Path(directory).glob("*.service"))
        except OSError:
            continue
        for path in entries:
            name = path.name
            if "@" in name or (scope, name) in seen or not UNIT_NAME.match(name):
                continue
            seen.add((scope, name))
            try:
                resolved = path.resolve()
            except OSError:
                continue
            # Skip masked units and aliases; the alias target is listed itself.
            if str(resolved) == "/dev/null" or resolved.name != name:
                continue
            if _is_dsu_unit(name, path):
                found.append((scope, name))
    return found


def _unit_from_cgroup(pid: int) -> tuple[str | None, str | None]:
    try:
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return None, None
    for line in cgroup.splitlines():
        path = line.split(":", 2)[-1]
        components = path.split("/")
        for component in reversed(components):
            if component.endswith(".service") and not component.startswith("user@"):
                scope = "user" if any(c.startswith("user@") for c in components) else "system"
                return component, scope
    return None, None


def _udp_sockets() -> dict[str, int]:
    """Map socket inodes to the local port of every bound UDP socket."""
    sockets: dict[str, int] = {}
    for table in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            columns = line.split()
            if len(columns) < 10:
                continue
            try:
                sockets[columns[9]] = int(columns[1].rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
    return sockets


def udp_port_owners() -> dict[int, list[PortOwner]]:
    """Return the processes that own each bound local UDP port.

    Other users' file descriptors are only visible with root privileges, which
    the Decky backend has.  Without them the result is simply incomplete.
    """
    sockets = _udp_sockets()
    owners: dict[int, list[PortOwner]] = {}
    if not sockets:
        return owners
    for process_dir in Path("/proc").iterdir():
        if not process_dir.name.isdigit():
            continue
        pid = int(process_dir.name)
        try:
            descriptors = list((process_dir / "fd").iterdir())
        except OSError:
            continue
        ports: set[int] = set()
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor)
            except OSError:
                continue
            if target.startswith("socket:["):
                port = sockets.get(target[8:-1])
                if port is not None:
                    ports.add(port)
        if not ports:
            continue
        try:
            process = (process_dir / "comm").read_text().strip()
        except OSError:
            process = str(pid)
        unit, scope = _unit_from_cgroup(pid)
        for port in ports:
            owners.setdefault(port, []).append(PortOwner(pid, process, unit, scope))
    return owners


def _parse_properties(output: str) -> dict[str, str]:
    properties = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            properties[key] = value
    return properties


async def read_service(scope: str, name: str, user: str, detected_by: str = "unit-file") -> DSUService:
    label = KNOWN_SERVICES.get(name, name.removesuffix(".service"))
    service = DSUService(name, scope, label, detected_by=detected_by)
    code, output, error = await run_systemctl(
        *scope_arguments(scope, user),
        "show",
        name,
        "--property=LoadState,ActiveState,SubState,UnitFileState,Description,Environment,ExecStart",
    )
    properties = _parse_properties(output)
    if code != 0 or properties.get("LoadState") in {None, "", "not-found"}:
        service.installed = False
        service.state = "not-installed"
        service.error = error or f"{name} is not installed"
        return service

    description = properties.get("Description", "")
    if name not in KNOWN_SERVICES and description and description != name:
        service.label = description
    service.state = properties.get("ActiveState") or "unknown"
    service.active = service.state == "active"
    service.unit_file_state = properties.get("UnitFileState") or "unknown"
    service.autostart = service.unit_file_state == "enabled"
    service.autostart_supported = service.unit_file_state in AUTOSTART_STATES
    service.ports = ports_from_environment(properties.get("Environment", ""))
    if not service.ports and name in KNOWN_SERVICES:
        service.ports = [KNOWN_SERVICE_PORT]
    if properties.get("LoadState") == "masked":
        service.error = f"{name} is masked"
        return service
    # A program installed outside /home and /etc (such as /LegionGoGyroDSU) is removed by SteamOS updates while its
    # unit in /etc stays behind: systemd then fails with 203/EXEC on every start.
    service.executable = executable_from_exec_start(properties.get("ExecStart", ""))
    if service.executable and not os.path.exists(service.executable):
        service.executable_missing = True
        service.error = f"Program missing: {service.executable}"
    return service


def owned_ports(owners: dict[int, list[PortOwner]], scope: str, name: str) -> set[int]:
    return {
        port
        for port, port_owners in owners.items()
        if any(owner.unit == name and owner.scope == scope for owner in port_owners)
    }


async def discover_services(
    user: str,
    user_home: str,
    extra_units: dict[tuple[str, str], str] | None = None,
) -> list[DSUService]:
    """Read the state of DSU unit files plus units found by other means."""
    candidates = {
        (scope, name): "unit-file"
        for scope, name in await asyncio.to_thread(find_unit_files, user_home)
    }
    for unit, detected_by in (extra_units or {}).items():
        if unit[0] in SCOPES and UNIT_NAME.match(unit[1]):
            candidates.setdefault(unit, detected_by)

    services = []
    for (scope, name), detected_by in candidates.items():
        try:
            service = await read_service(scope, name, user, detected_by)
        except Exception as error:
            service = DSUService(
                name, scope, KNOWN_SERVICES.get(name, name), installed=False,
                state="error", detected_by=detected_by, error=str(error),
            )
        if service.installed:
            services.append(service)

    services.sort(key=lambda service: (service.scope != "system", service.label.lower()))
    return services
