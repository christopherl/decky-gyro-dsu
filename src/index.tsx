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
  executable?: string | null;
  executable_missing?: boolean;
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

// Model size in CSS pixels: a Legion Go 2-like handheld with detachable controllers.
const W = 192;
const H = 80;
const D = 12; // thickness
const R = 18; // corner radius

const viewerStyle = {
  position: "relative" as const,
  height: "150px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  perspective: "600px",
  perspectiveOrigin: "50% 40%",
  overflow: "hidden",
  borderRadius: "8px",
  background: "radial-gradient(120% 100% at 50% 0%, rgba(88, 155, 255, 0.22), rgba(10, 14, 20, 0.55))",
};
const groundShadowStyle = {
  position: "absolute" as const,
  left: "50%",
  bottom: "10px",
  width: "160px",
  height: "16px",
  marginLeft: "-80px",
  borderRadius: "50%",
  background: "radial-gradient(closest-side, rgba(0, 0, 0, 0.45), rgba(0, 0, 0, 0))",
};
const deviceStyle = {
  width: `${W}px`,
  height: `${H}px`,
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
const RING = "#5ee6ff";

function Stick({ x, y }: { x: number; y: number }) {
  return (
    <div style={{ position: "absolute", left: x - 10, top: y - 10, width: 20, height: 20, borderRadius: "50%",
      background: "#0b0e12", border: `1.5px solid ${RING}`, boxSizing: "border-box",
      boxShadow: `0 0 6px rgba(94, 230, 255, 0.65), inset 0 0 3px rgba(94, 230, 255, 0.4)` }}>
      <div style={{ position: "absolute", inset: 3, borderRadius: "50%",
        background: "radial-gradient(circle at 35% 30%, #5b6676, #1f252d 60%, #0d1014)",
        boxShadow: "0 1px 2px rgba(0, 0, 0, 0.8)" }} />
    </div>
  );
}

function DPad({ x, y }: { x: number; y: number }) {
  const arm = { position: "absolute" as const, background: "linear-gradient(#2a313b, #12161b)", borderRadius: 1.5,
    boxShadow: "inset 0 0.5px 0 rgba(255, 255, 255, 0.2)" };
  return (
    <>
      <div style={{ ...arm, left: x - 7, top: y - 2.5, width: 14, height: 5 }} />
      <div style={{ ...arm, left: x - 2.5, top: y - 7, width: 5, height: 14 }} />
    </>
  );
}

function FaceButtons({ x, y }: { x: number; y: number }) {
  const offsets = [[0, -6], [6, 0], [0, 6], [-6, 0]];
  return (
    <>
      {offsets.map(([dx, dy]) => (
        <div key={`${dx}:${dy}`} style={{ position: "absolute", left: x + dx - 2.75, top: y + dy - 2.75, width: 5.5,
          height: 5.5, borderRadius: "50%", background: "radial-gradient(circle at 35% 30%, #c8d1dc, #6c7684)",
          boxShadow: "0 0.5px 1px rgba(0, 0, 0, 0.7)" }} />
      ))}
    </>
  );
}

function Controller({ side }: { side: "left" | "right" }) {
  const left = side === "left";
  return (
    <div style={{ position: "absolute", top: 0, bottom: 0, width: 40, [side]: 0,
      borderRadius: left ? `${R}px 6px 6px ${R}px` : `6px ${R}px ${R}px 6px`,
      background: "linear-gradient(160deg, #39424f, #222932 55%, #191e25)",
      boxShadow: `inset 0 1px 0 rgba(255, 255, 255, 0.16), inset ${left ? -1 : 1}px 0 0 rgba(0, 0, 0, 0.6)` }}>
      {left ? (
        <>
          <Stick x={20} y={23} />
          <DPad x={20} y={55} />
          <div style={{ position: "absolute", left: 31, top: 8, width: 4, height: 2.5, borderRadius: 1.5, background: "#8b96a5" }} />
        </>
      ) : (
        <>
          <FaceButtons x={20} y={23} />
          <Stick x={20} y={55} />
          <div style={{ position: "absolute", left: 5, top: 8, width: 4, height: 2.5, borderRadius: 1.5, background: "#8b96a5" }} />
        </>
      )}
    </div>
  );
}

function FrontFace() {
  return (
    <div style={{ ...faceStyle, inset: 0, transform: `translateZ(${D / 2}px)`, borderRadius: R,
      background: "linear-gradient(160deg, #2b3340, #171c23)" }}>
      <Controller side="left" />
      <Controller side="right" />
      <div style={{ position: "absolute", left: 41, right: 41, top: 4, bottom: 4, borderRadius: 6, background: "#05070a",
        boxShadow: "inset 0 0 0 1px #343d49" }}>
        <div style={{ position: "absolute", inset: "4px 5px", borderRadius: 3, overflow: "hidden",
          background: "radial-gradient(120% 95% at 18% 12%, #6fe3ff, #2f74d8 38%, #1c2c72 72%, #11153a)" }}>
          {[0, 1, 2, 3].map((i) => (
            <div key={i} style={{ position: "absolute", bottom: 7, left: 8 + i * 22, width: 18, height: 24, borderRadius: 2,
              background: i === 0 ? "rgba(255, 255, 255, 0.55)" : "rgba(255, 255, 255, 0.2)" }} />
          ))}
          <div style={{ position: "absolute", inset: 0,
            background: "linear-gradient(115deg, rgba(255, 255, 255, 0.28), rgba(255, 255, 255, 0.04) 40%, rgba(255, 255, 255, 0) 41%)" }} />
        </div>
      </div>
    </div>
  );
}

function BackFace() {
  const grip = (side: "left" | "right") => ({ position: "absolute" as const, top: 6, bottom: 6, width: 34, [side]: 4,
    borderRadius: 14, background: "linear-gradient(90deg, #2c3541, #1a2028)",
    boxShadow: "inset 0 1px 0 rgba(255, 255, 255, 0.1), 0 1px 3px rgba(0, 0, 0, 0.5)" });
  return (
    <div style={{ ...faceStyle, inset: 0, transform: `rotateY(180deg) translateZ(${D / 2}px)`, borderRadius: R,
      background: "linear-gradient(200deg, #29313d, #12171d)" }}>
      <div style={grip("left")} />
      <div style={grip("right")} />
      <div style={{ position: "absolute", left: 60, right: 60, top: 9, height: 8, borderRadius: 2,
        background: "repeating-linear-gradient(90deg, #0a0d11 0 2px, #222a34 2px 5px)" }} />
      <div style={{ position: "absolute", left: 50, right: 50, bottom: 9, height: 30, borderRadius: 4,
        border: "1px solid #3a4452", background: "linear-gradient(#1b2129, #151a20)" }} />
    </div>
  );
}

function Edges() {
  const edge = { ...faceStyle, background: "linear-gradient(90deg, #161b22, #3b4655 50%, #161b22)" };
  const shoulder = (side: "left" | "right") => ({ position: "absolute" as const, top: 2, bottom: 2, width: 26, [side]: 4,
    borderRadius: 3, background: "linear-gradient(#4a5564, #20262e)" });
  return (
    <>
      {/* top: shoulder buttons and the power button */}
      <div style={{ ...edge, left: R / 2, top: H / 2 - D / 2, width: W - R, height: D,
        transform: `rotateX(90deg) translateZ(${H / 2}px)` }}>
        <div style={shoulder("left")} />
        <div style={shoulder("right")} />
        <div style={{ position: "absolute", left: "50%", top: 4, width: 10, height: 3, marginLeft: -5, borderRadius: 2,
          background: RING, boxShadow: "0 0 4px rgba(94, 230, 255, 0.8)" }} />
      </div>
      {/* bottom: USB-C */}
      <div style={{ ...edge, left: R / 2, top: H / 2 - D / 2, width: W - R, height: D,
        transform: `rotateX(-90deg) translateZ(${H / 2}px)`, background: "linear-gradient(90deg, #11151b, #262e38 50%, #11151b)" }}>
        <div style={{ position: "absolute", left: "50%", top: 4, width: 9, height: 3, marginLeft: -4.5, borderRadius: 2,
          background: "#05070a", boxShadow: "inset 0 0 0 0.5px #59657a" }} />
      </div>
      {/* sides */}
      {[-90, 90].map((angle) => (
        <div key={angle} style={{ ...edge, left: W / 2 - D / 2, top: R / 2, width: D, height: H - R,
          transform: `rotateY(${angle}deg) translateZ(${W / 2}px)`, background: "linear-gradient(#323c49, #141920)" }} />
      ))}
    </>
  );
}

// The backend's angles are Z-Y-X Euler angles (R = Rz·Ry·Rx, OrientationFilter._euler) in the device frame: x right,
// y to the top edge, z out of the screen. CSS's y axis points down (z still towards the viewer), which mirrors y:
// rotations about x and z change sign, rotations about y keep it. The rotation goes to CSS as one matrix: near a
// quarter turn about y (panning) the Euler angles swing through ±90°, and a transition over separate rotate()
// functions would interpolate each of them on its own and make the model flail, while the matrix stays smooth.
function orientationMatrix({ roll, pitch, yaw }: Orientation): string {
  const rad = Math.PI / 180;
  const [cz, sz] = [Math.cos(-roll * rad), Math.sin(-roll * rad)];
  const [cy, sy] = [Math.cos(yaw * rad), Math.sin(yaw * rad)];
  const [cx, sx] = [Math.cos(-pitch * rad), Math.sin(-pitch * rad)];
  // Rz · Ry · Rx, row by row
  const m = [
    [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
    [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
    [-sy, cy * sx, cy * cx],
  ];
  // matrix3d takes the 4x4 matrix column by column
  const columns = [0, 1, 2].flatMap((c) => [m[0][c], m[1][c], m[2][c], 0]);
  return `matrix3d(${[...columns, 0, 0, 0, 1].map((v) => +v.toFixed(5)).join(",")})`;
}

function DeviceModel({ orientation }: { orientation: Orientation }) {
  const transform = orientationMatrix(orientation);
  return (
    <div style={viewerStyle}>
      <div style={groundShadowStyle} />
      <div style={{ ...deviceStyle, transform }}>
        <FrontFace />
        <BackFace />
        <Edges />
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
              description="Install a DSU server such as lg2dsu (Legion Go 2), LegionGoSGyroDSU or SteamDeckGyroDSU as a systemd service."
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
                disabled={busy || (service.executable_missing && !service.active)}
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
