import {
  ButtonItem,
  DialogButton,
  DropdownItem,
  Field,
  PanelSection,
  PanelSectionRow,
  TextField,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import { Fragment, useCallback, useEffect, useState } from "react";

interface PortOwner {
  pid: number;
  process: string;
  unit?: string | null;
  scope?: string | null;
}

interface PortStatus {
  port: number;
  reachable: boolean;
  controllers: number[];
  default: boolean;
  configured: boolean;
  owner: PortOwner | null;
  error?: string | null;
}

interface DSUService {
  id: string;
  name: string;
  scope: "system" | "user";
  label: string;
  active: boolean;
  state: string;
  autostart: boolean;
  autostart_supported: boolean;
  unit_file_state: string;
  ports: number[];
  detected_by: "unit-file" | "port";
  error?: string | null;
}

interface Overview {
  defaultPort: number;
  extraPorts: number[];
  ports: PortStatus[];
  services: DSUService[];
  error?: string | null;
}

interface StreamStatus {
  started: boolean;
  port?: number;
  error?: string;
}

interface Orientation {
  roll: number;
  pitch: number;
  yaw: number;
}

interface MotionConnection {
  connected: boolean;
  error?: string;
}

const getOverview = callable<[], Overview>("get_overview");
const addPort = callable<[port: number], Overview>("add_port");
const removePort = callable<[port: number], Overview>("remove_port");
const setServiceRunning = callable<[serviceId: string, running: boolean], Overview>("set_service_running");
const setServiceAutostart = callable<[serviceId: string, enabled: boolean], Overview>("set_service_autostart");
const startMotionStream = callable<[port: number], StreamStatus>("start_motion_stream");
const stopMotionStream = callable<[], StreamStatus>("stop_motion_stream");
const recenterMotion = callable<[], void>("recenter_motion");

const TITLE = "Gyro DSU";

const emptyOverview: Overview = { defaultPort: 26760, extraPorts: [], ports: [], services: [] };

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function StatusDot({ on }: { on: boolean }) {
  return (
    <span
      style={{
        display: "inline-block",
        width: 8,
        height: 8,
        marginRight: 8,
        borderRadius: "50%",
        background: on ? "#59bf40" : "#6b7581",
        boxShadow: on ? "0 0 6px rgba(89,191,64,.8)" : undefined,
      }}
    />
  );
}

function portDescription(status: PortStatus) {
  if (status.error) {
    return status.error;
  }
  if (!status.reachable) {
    return "No DSU server responding";
  }
  const parts = [
    status.controllers.length === 0
      ? "Responding, no controller connected"
      : `Responding · slot ${status.controllers.join(", ")}`,
  ];
  if (status.owner) {
    parts.push(status.owner.unit ?? status.owner.process);
  }
  return parts.join(" · ");
}

function serviceDescription(service: DSUService) {
  const parts = [
    service.name,
    service.scope === "user" ? "user service" : "system service",
  ];
  if (service.ports.length > 0) {
    parts.push(`port ${service.ports.join(", ")}`);
  }
  parts.push(service.state);
  return service.error ? `${parts.join(" · ")} · ${service.error}` : parts.join(" · ");
}

const viewerStyle = {
  height: "150px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  perspective: "500px",
  overflow: "hidden",
  borderRadius: "8px",
  background: "radial-gradient(circle at center, rgba(88, 155, 255, 0.18), rgba(0, 0, 0, 0.2))",
};

const deviceStyle = {
  width: "176px",
  height: "72px",
  position: "relative" as const,
  transformStyle: "preserve-3d" as const,
  transformOrigin: "50% 50%",
  transition: "transform 45ms linear",
};

const faceStyle = {
  position: "absolute" as const,
  boxSizing: "border-box" as const,
  backfaceVisibility: "hidden" as const,
};

function DeviceModel({ orientation }: { orientation: Orientation }) {
  const transform = `rotateX(${orientation.pitch.toFixed(2)}deg) rotateY(${(-orientation.yaw).toFixed(2)}deg) rotateZ(${(-orientation.roll).toFixed(2)}deg)`;
  return (
    <div style={viewerStyle}>
      <div style={{ ...deviceStyle, transform }}>
        <div style={{ ...faceStyle, inset: 0, transform: "translateZ(9px)", borderRadius: "16px", background: "#171d25", boxShadow: "0 12px 22px rgba(0,0,0,.5)" }}>
          <div style={{ position: "absolute", inset: "8px 25px", borderRadius: "8px", background: "#242b35", border: "2px solid #748293" }}>
            <div style={{ position: "absolute", inset: "7px 10px", borderRadius: "3px", background: "linear-gradient(135deg, #387cc7, #67d3ca)" }} />
          </div>
          <div style={{ position: "absolute", left: 0, top: 3, width: 35, height: 66, borderRadius: "16px 6px 6px 16px", background: "#202732", border: "2px solid #748293" }}>
            <div style={{ position: "absolute", left: 10, top: 16, width: 13, height: 13, borderRadius: "50%", background: "#0d1117", border: "2px solid #8995a3" }} />
          </div>
          <div style={{ position: "absolute", right: 0, top: 3, width: 35, height: 66, borderRadius: "6px 16px 16px 6px", background: "#202732", border: "2px solid #748293" }}>
            <div style={{ position: "absolute", right: 10, top: 31, width: 13, height: 13, borderRadius: "50%", background: "#0d1117", border: "2px solid #8995a3" }} />
          </div>
        </div>
        <div style={{ ...faceStyle, inset: 0, transform: "rotateY(180deg) translateZ(9px)", borderRadius: "16px", background: "linear-gradient(145deg, #11161d, #2d3743)", border: "2px solid #596573" }}>
          <div style={{ position: "absolute", inset: "13px 42px", borderRadius: "6px", border: "1px solid #46515d", background: "#181f27" }} />
        </div>
        <div style={{ ...faceStyle, left: 0, top: 27, width: 176, height: 18, transform: "rotateX(90deg) translateZ(36px)", background: "linear-gradient(90deg, #27313c, #657789, #27313c)", border: "1px solid #8291a0" }}>
          <div style={{ position: "absolute", left: 68, right: 68, top: 2, height: 3, borderRadius: "2px", background: "#69e0d2", boxShadow: "0 0 5px rgba(105,224,210,.8)" }} />
        </div>
        <div style={{ ...faceStyle, left: 0, top: 27, width: 176, height: 18, transform: "rotateX(-90deg) translateZ(36px)", background: "#111820", border: "1px solid #3d4854" }} />
        <div style={{ ...faceStyle, left: 79, top: 0, width: 18, height: 72, transform: "rotateY(-90deg) translateZ(88px)", background: "linear-gradient(#303b47, #151b22)", border: "1px solid #596675" }} />
        <div style={{ ...faceStyle, left: 79, top: 0, width: 18, height: 72, transform: "rotateY(90deg) translateZ(88px)", background: "linear-gradient(#303b47, #151b22)", border: "1px solid #596675" }} />
      </div>
    </div>
  );
}

function GamepadIcon() {
  return (
    <svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor">
      <path d="M7 6h10a5 5 0 0 1 4.8 6.4l-1.3 4.4a2.8 2.8 0 0 1-4.6 1.3L14 16h-4l-1.9 2.1a2.8 2.8 0 0 1-4.6-1.3l-1.3-4.4A5 5 0 0 1 7 6Zm-.5 3v2H4.5v2h2v2h2v-2h2v-2h-2V9h-2Zm9.5 2a1 1 0 1 0 0 2 1 1 0 0 0 0-2Zm2.5 2a1 1 0 1 0 0 2 1 1 0 0 0 0-2Z" />
    </svg>
  );
}

function Content() {
  const [overview, setOverview] = useState<Overview>(emptyOverview);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState<string>();
  const [newPort, setNewPort] = useState("");
  const [live, setLive] = useState(false);
  const [livePort, setLivePort] = useState<number>();
  const [motionConnected, setMotionConnected] = useState(false);
  const [motionError, setMotionError] = useState<string>();
  const [orientation, setOrientation] = useState<Orientation>({ roll: 0, pitch: 0, yaw: 0 });

  const reachablePorts = overview.ports.filter((status) => status.reachable).map((status) => status.port);
  const selectedPort = livePort !== undefined && reachablePorts.includes(livePort) ? livePort : reachablePorts[0];

  const stopLive = useCallback(async () => {
    setLive(false);
    setMotionConnected(false);
    setOrientation({ roll: 0, pitch: 0, yaw: 0 });
    await stopMotionStream();
  }, []);

  // Apply a backend overview; every mutating call returns a fresh one.
  const apply = useCallback((next: Overview, showError: boolean) => {
    setOverview(next);
    if (showError && next.error) {
      toaster.toast({ title: TITLE, body: next.error });
    }
    return next;
  }, []);

  const run = useCallback(
    async (key: string, action: () => Promise<Overview>, showError = true) => {
      setPending(key);
      try {
        return apply(await action(), showError);
      } catch (error) {
        toaster.toast({ title: TITLE, body: errorMessage(error) });
        return undefined;
      } finally {
        setPending(undefined);
        setLoading(false);
      }
    },
    [apply],
  );

  useEffect(() => {
    void run("refresh", getOverview);
  }, [run]);

  useEffect(() => {
    const sampleListener = addEventListener<[Orientation]>("motion_sample", setOrientation);
    const connectionListener = addEventListener<[MotionConnection]>("motion_connection", (connection) => {
      setMotionConnected(connection.connected);
      setMotionError(connection.error);
    });
    return () => {
      removeEventListener("motion_sample", sampleListener);
      removeEventListener("motion_connection", connectionListener);
      void stopMotionStream();
    };
  }, []);

  // Close the live view when the server it watches disappears.
  useEffect(() => {
    if (live && livePort !== undefined && !reachablePorts.includes(livePort)) {
      void stopLive();
    }
  }, [live, livePort, reachablePorts.join(","), stopLive]);

  const busy = loading || pending !== undefined;

  const submitPort = async () => {
    const port = Number(newPort.trim());
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      toaster.toast({ title: TITLE, body: "Enter a port between 1 and 65535" });
      return;
    }
    const next = await run("add-port", () => addPort(port));
    if (next && !next.error) {
      setNewPort("");
    }
  };

  const toggleService = async (service: DSUService, running: boolean) => {
    const next = await run(`run:${service.id}`, () => setServiceRunning(service.id, running));
    if (next && !next.error) {
      toaster.toast({ title: TITLE, body: `${service.label} ${running ? "started" : "stopped"}` });
    }
  };

  const toggleAutostart = async (service: DSUService, enabled: boolean) => {
    const next = await run(`autostart:${service.id}`, () => setServiceAutostart(service.id, enabled));
    if (next && !next.error) {
      toaster.toast({
        title: TITLE,
        body: `Autostart ${enabled ? "enabled" : "disabled"} for ${service.label}`,
      });
    }
  };

  const toggleLive = async (enabled: boolean, port = selectedPort) => {
    setMotionError(undefined);
    if (!enabled || port === undefined) {
      await stopLive();
      return;
    }

    setLive(true);
    setLivePort(port);
    try {
      const result = await startMotionStream(port);
      if (!result.started) {
        throw new Error(result.error ?? "Unable to start the DSU live view");
      }
    } catch (error) {
      const message = errorMessage(error);
      setLive(false);
      setMotionError(message);
      toaster.toast({ title: "Unable to start live rotation", body: message });
    }
  };

  const liveDescription = motionError
    ? motionError
    : selectedPort === undefined
      ? "Requires a responding DSU server"
      : !live
        ? "No additional network or rendering activity"
        : motionConnected
          ? `Receiving motion data from port ${selectedPort}`
          : "Waiting for DSU motion data…";

  return (
    <Fragment>
      <PanelSection title="DSU Server">
        {loading && (
          <PanelSectionRow>
            <Field label="Checking DSU ports…" />
          </PanelSectionRow>
        )}
        {overview.ports.map((status) => (
          <PanelSectionRow key={status.port}>
            <Field
              label={
                <span>
                  <StatusDot on={status.reachable} />
                  {`Port ${status.port}${status.default ? " (default)" : ""}`}
                </span>
              }
              description={portDescription(status)}
              childrenContainerWidth="min"
            >
              {status.configured && (
                <DialogButton
                  style={{ minWidth: 0, padding: "4px 12px" }}
                  disabled={busy}
                  onClick={() => void run(`remove-port:${status.port}`, () => removePort(status.port))}
                >
                  Remove
                </DialogButton>
              )}
            </Field>
          </PanelSectionRow>
        ))}
        <PanelSectionRow>
          <TextField
            label="Additional port"
            mustBeNumeric
            rangeMin={1}
            rangeMax={65535}
            value={newPort}
            disabled={busy}
            onChange={(event) => setNewPort(event.target.value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy || newPort.trim() === ""} onClick={() => void submitPort()}>
            Add port
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy} onClick={() => void run("refresh", getOverview)}>
            Refresh
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title="DSU Services">
        {!loading && overview.services.length === 0 && (
          <PanelSectionRow>
            <Field
              label="No DSU services found"
              description="Install a DSU server such as LegionGoSGyroDSU or SteamDeckGyroDSU as a systemd service."
            />
          </PanelSectionRow>
        )}
        {overview.services.map((service) => (
          <Fragment key={service.id}>
            <PanelSectionRow>
              <ToggleField
                label={service.label}
                description={serviceDescription(service)}
                checked={service.active}
                disabled={busy}
                onChange={(running) => void toggleService(service, running)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField
                label="Autostart"
                description={
                  service.autostart_supported
                    ? service.autostart ? "Starts automatically at boot" : "Started manually"
                    : `Not configurable (${service.unit_file_state})`
                }
                indentLevel={1}
                checked={service.autostart}
                disabled={busy || !service.autostart_supported}
                onChange={(enabled) => void toggleAutostart(service, enabled)}
              />
            </PanelSectionRow>
          </Fragment>
        ))}
      </PanelSection>
      <PanelSection title="Live Rotation">
        {reachablePorts.length > 1 && (
          <PanelSectionRow>
            <DropdownItem
              label="DSU server"
              rgOptions={reachablePorts.map((port) => ({ data: port, label: `Port ${port}` }))}
              selectedOption={selectedPort}
              disabled={busy}
              onChange={(option) => {
                setLivePort(option.data);
                if (live) {
                  void toggleLive(true, option.data);
                }
              }}
            />
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <ToggleField
            label="Show device orientation"
            description={liveDescription}
            checked={live}
            disabled={selectedPort === undefined || busy}
            onChange={(enabled) => void toggleLive(enabled)}
          />
        </PanelSectionRow>
        {live && (
          <Fragment>
            <PanelSectionRow>
              <DeviceModel orientation={orientation} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem layout="below" onClick={() => void recenterMotion()}>
                Recenter orientation
              </ButtonItem>
            </PanelSectionRow>
          </Fragment>
        )}
      </PanelSection>
    </Fragment>
  );
}

export default definePlugin(() => ({
  name: TITLE,
  titleView: <div className={staticClasses.Title}>{TITLE}</div>,
  content: <Content />,
  icon: <GamepadIcon />,
}));
