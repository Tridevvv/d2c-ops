"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import { stations, type Station } from "./city";
import type { Theme } from "./themes";

type CameraAction = "reset" | "closer" | "farther" | "overview" | `district:${Station}`;
type Props = {
  map: RefObject<HTMLElement | null>;
  palette: Theme;
  reduced: boolean;
  onDistrict: (id: Station) => void;
  onReady: (value: boolean) => void;
};
type Position = { x?: number; y?: number; visible: boolean };
const districtNames = Object.keys(stations) as Station[];

function place(element: HTMLElement, point: Position) {
  element.dataset.onScreen = String(point.visible);
  if (typeof point.x === "number" && Number.isFinite(point.x) &&
      typeof point.y === "number" && Number.isFinite(point.y)) {
    element.style.setProperty("--world-left", `${point.x * 100}%`);
    element.style.setProperty("--world-top", `${point.y * 100}%`);
  }
}

export default function GodotRenderer({ map, palette, reduced, onDistrict, onReady }: Props) {
  const frame = useRef<HTMLIFrameElement>(null);
  const inputs = useRef({ palette, reduced, onDistrict, onReady });
  const command = useRef<{ id: number; action: CameraAction }>({ id: 0, action: "reset" });
  const lastPayload = useRef("");
  const [exportAvailable, setExportAvailable] = useState(false);
  const [ready, setReady] = useState(false);
  const [view, setView] = useState<CameraAction>("reset");
  const [failure, setFailure] = useState(false);
  const [availableDistricts, setAvailableDistricts] = useState<Station[]>([]);

  useEffect(() => { inputs.current = { palette, reduced, onDistrict, onReady }; }, [palette, reduced, onDistrict, onReady]);
  useEffect(() => {
    let disposed = false;
    let started = false;
    let rejected = false;
    const controller = new AbortController();

    function fallback() {
      if (disposed) return;
      rejected = true;
      setFailure(true);
      setExportAvailable(false);
      setReady(false);
      inputs.current.onReady(false);
    }

    function receive(event: MessageEvent) {
      if (rejected || event.origin !== window.location.origin || event.source !== frame.current?.contentWindow ||
          event.data?.type !== "d2c-godot") return;
      const data = event.data;
      if (data.kind === "ready") {
        started = true;
        lastPayload.current = "";
        setReady(true);
        inputs.current.onReady(true);
      } else if (data.kind === "error") {
        fallback();
      } else if (data.kind === "district" && districtNames.includes(data.id)) {
        inputs.current.onDistrict(data.id);
      } else if (data.kind === "positions" && map.current) {
        const available = districtNames.filter(id => data.markers?.[id]);
        setAvailableDistricts(previous =>
          previous.length === available.length && previous.every((id, index) => id === available[index])
            ? previous : available);
        for (const id of districtNames) {
          const element = map.current.querySelector<HTMLElement>(`[data-district="${id}"]`);
          if (!element) continue;
          if (data.markers?.[id]) {
            delete element.dataset.exportMissing;
            place(element, data.markers[id]);
          } else {
            element.dataset.exportMissing = "true";
            element.dataset.onScreen = "true";
          }
        }
        const carriers = map.current.querySelectorAll<HTMLElement>("[data-route-from]");
        carriers.forEach((element, index) => {
          if (data.couriers?.[index]) place(element, data.couriers[index]);
          else element.dataset.onScreen = "false";
        });
      }
    }

    function send() {
      if (!frame.current?.contentWindow || !map.current || document.hidden) return;
      const workers: Partial<Record<Station, string>> = {};
      for (const id of districtNames) {
        const station = map.current.querySelector<HTMLElement>(`[data-district="${id}"]`);
        if (station?.dataset.workerState) workers[id] = station.dataset.workerState;
      }
      const couriers = Array.from(map.current.querySelectorAll<HTMLElement>("[data-route-from]")).map(carrier => {
        const motion = carrier.getAnimations().find(animation => animation.effect?.getComputedTiming().progress !== null);
        const progress = Math.min(1, (motion?.effect?.getComputedTiming().progress ?? 1) / 0.82);
        return {
          from: carrier.dataset.routeFrom, to: carrier.dataset.routeTo, progress,
          moving: motion?.playState === "running" && !inputs.current.reduced,
        };
      });
      const snapshot = { palette: inputs.current.palette, reduced: inputs.current.reduced, workers, couriers, command: command.current };
      const payload = JSON.stringify(snapshot);
      if (payload === lastPayload.current) return;
      lastPayload.current = payload;
      frame.current.contentWindow.postMessage({ type: "d2c-city-state", snapshot }, window.location.origin);
    }

    window.addEventListener("message", receive);
    const timer = window.setInterval(send, 35);
    const deadline = window.setTimeout(() => { if (!started) fallback(); }, 90000);
    void fetch("/godot/index.html", { method: "HEAD", cache: "no-store", signal: controller.signal })
      .then(response => {
        if (disposed) return;
        if (!response.ok) fallback();
        else setExportAvailable(true);
      })
      .catch(() => { if (!disposed) fallback(); });

    return () => {
      disposed = true;
      controller.abort();
      window.removeEventListener("message", receive);
      window.clearInterval(timer);
      window.clearTimeout(deadline);
    };
  }, [map]);

  function cameraAction(action: CameraAction) {
    if (action !== "closer" && action !== "farther") setView(action);
    command.current = { id: command.current.id + 1, action };
  }

  return <>
    <div className="world-canvas">
      {exportAvailable && <iframe ref={frame} title="Godot 3D Agent City" src="/godot/index.html"
        onLoad={() => { lastPayload.current = ""; }} tabIndex={-1} />}
    </div>
    {ready && <div className="camera-tools" aria-label="3D camera controls">
      <button type="button" className="hud-button" onClick={() => cameraAction("closer")} aria-label="Zoom in">+</button>
      <button type="button" className="hud-button" onClick={() => cameraAction("farther")} aria-label="Zoom out">−</button>
      <label className="camera-select"><span>View</span>
        <select aria-label="Camera view" value={view} onChange={event => {
          const value = event.target.value;
          if (value.startsWith("inspect:")) {
            onDistrict(value.slice("inspect:".length) as Station);
          } else {
            cameraAction(value as CameraAction);
          }
        }}>
          <option value="reset">City panorama</option>
          <option value="overview">City overview</option>
          {availableDistricts.map(id => <option key={id} value={`district:${id}`}>{stations[id].name}</option>)}
          {districtNames.filter(id => !availableDistricts.includes(id)).map(id =>
            <option key={id} value={`inspect:${id}`}>Inspect {stations[id].name}</option>)}
        </select>
      </label>
      <button type="button" className="hud-button" onClick={() => cameraAction(view)}>Reset</button>
      <span className="camera-hint">Drag to orbit</span>
    </div>}
    {failure && <div className="godot-fallback" role="status">
      3D city unavailable. You can still inspect agents and review cases.
    </div>}
  </>;
}
