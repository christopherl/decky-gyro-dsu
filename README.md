# Gyro DSU for Decky Loader

A Decky Loader plugin that checks whether a DSU (Cemuhook motion) server is
available for emulators such as Cemu and Eden, manages the services that
provide one, and visualizes the handheld's orientation in real time.

Formerly *Legion Go Gyro DSU*. Since 0.4.0 the plugin is no longer tied to a
single DSU server, so it was renamed. If you used a previous version, uninstall
**Legion Go Gyro DSU** in Decky after installing **Gyro DSU**.

## DSU servers

Emulators read gyro and accelerometer data from a DSU server over UDP. The
plugin probes `127.0.0.1:26760`, the default DSU port, and any additional
ports you add in the Quick Access menu. For each port it shows whether a DSU
server answers, which controller slots are connected and, when it can be
determined, which service or process owns the port.

Probing uses the protocol's read-only *version* and *controller information*
requests; it never subscribes to motion data or sends controller input.

Any DSU server works. Tested service providers include:

- lg2dsu (`lg2dsu.service`, user service), the recommended server on the Legion Go 2.
  It reads the motion data InputPlumber already forwards, needs no root and,
  living in the home directory, survives SteamOS updates.
- [LegionGoSGyroDSU](https://github.com/Sooly890/LegionGoSGyroDSU)
  (`lgsdsu.service`), the original open source project by Sooly890. The
  Legion Go 2 HID motion backend is currently developed in
  [christopherl's fork](https://github.com/christopherl/LegionGoSGyroDSU/tree/feature/legion-hid-motion-source).
- LegionGoGyroDSU (`lgdsu.service`). Its installer puts the program in
  `/LegionGoGyroDSU`, which a SteamOS update removes while the unit in `/etc`
  stays behind (see below).
- [SteamDeckGyroDSU](https://github.com/kmicki/SteamDeckGyroDSU)
  (`sdgyrodsu.service`, user service)

## Service discovery

The **DSU Services** section lists systemd services that provide a DSU server.
A service is detected when

- its unit file is a known DSU server (see above),
- its name contains `dsu`, or its unit file mentions `DSU` or `Cemuhook`
  (system units and the Decky user's user units are scanned), or
- its process currently owns a port on which a DSU server answers.

Each service can be started and stopped, and **Autostart** enables or
disables it at boot (`systemctl enable`/`disable`). Units without an
`[Install]` section (for example `static` units) cannot be autostarted.
The service's port is read from a `…PORT=` variable in its environment
(including drop-ins) or from the socket the running process owns; the known
servers above fall back to the DSU default port 26760. Before a
service starts, the plugin checks that no other process already holds that
port, because two DSU servers cannot share one.

When a service's program (the first `ExecStart=` command) no longer exists,
the service shows *Program missing* and cannot be started. This happens to
servers installed outside `/home` and `/etc` after a SteamOS update; such a
service's **Autostart** can still be switched off.

## Requirements

- Decky Loader
- systemd
- A DSU server, for example one of the services listed above

The plugin requests Decky's root backend because controlling system services
and seeing which process owns a port require elevated privileges. The backend
only runs fixed `systemctl` operations (`show`, `start`, `stop`, `enable`,
`disable`) against units that its own discovery returned; the frontend cannot
supply an arbitrary unit name or shell command.

## Behavior

- Ports and services are checked when the plugin opens, after every action
  and when the user selects **Refresh**. There is no background polling.
- Additional ports are stored in Decky's plugin settings directory. The
  default port is always checked.
- **Live Rotation** subscribes to controller slot zero of a responding DSU
  server and displays the current device orientation as a small 3D model.
  When several servers respond, the server can be chosen.
- **Recenter orientation** makes the current position the visual origin.
- The DSU client and 3D rendering run only while **Live Rotation** is switched
  on. Closing/unloading the plugin or stopping the watched service closes the
  client.
- All DSU traffic stays on the device: the plugin only connects to
  `127.0.0.1`.

## Live rotation details

The Python backend implements the public DSU/Cemuhook UDP protocol directly.
It validates the server header, packet size, message type, controller state and
CRC before using a sample. A one-second subscription keepalive lets the server
remove abandoned clients promptly.

The orientation estimator integrates the gyroscope and uses gravity measured by
the accelerometer to limit roll and pitch drift. DSU does not provide a compass,
so yaw is relative and can drift over time; use **Recenter orientation** when
needed. Frontend updates are capped at 30 Hz to avoid unnecessary Quick Access
menu rendering and battery usage.

## Development

Install pnpm 9 and build the frontend:

```bash
npm install --global pnpm@9
pnpm install
pnpm run typecheck
pnpm run build

python3 -m unittest discover -s tests -v
```

Decky Loader expects the distributable plugin to contain:

```text
dist/index.js
main.py
py_modules/dsu_client.py
py_modules/dsu_services.py
package.json
plugin.json
LICENSE
```

## Releases

Every push to `main` builds the plugin and runs the tests in GitHub Actions.
When the version in `package.json` has no `v<version>` tag yet, the workflow
also packages the plugin and publishes a GitHub release with the zip. The body
of the commit that bumps the version becomes the release notes.

For deployment and packaging, follow the current
[Decky plugin template](https://github.com/SteamDeckHomebrew/decky-plugin-template).
