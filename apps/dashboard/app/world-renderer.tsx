"use client";

import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import {
  ACESFilmicToneMapping, OrthographicCamera, PCFShadowMap, PMREMGenerator, Raycaster, Vector2, Vector3, WebGLRenderer,
  type BufferGeometry, type Material, type Mesh,
} from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";
import { buildWorld, districtMarker, type District } from "./world-model";
import type { Theme } from "./themes";

type CameraAction = "reset" | "closer" | "farther";
type Props = {
  map: RefObject<HTMLElement | null>;
  palette: Theme;
  reduced: boolean;
  onDistrict: (id: District) => void;
  onReady: (value: boolean) => void;
};

const districtNames: District[] = ["supervisor", "shopify", "backend", "order", "support", "operator"];

export default function WorldRenderer({ map, palette, reduced, onDistrict, onReady }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const inputs = useRef({ palette, reduced, onDistrict, onReady });
  const cameraAction = useRef<(action: CameraAction) => void>(() => {});
  const [ready, setReady] = useState(false);

  useEffect(() => { inputs.current = { palette, reduced, onDistrict, onReady }; }, [palette, reduced, onDistrict, onReady]);
  useEffect(() => {
    const surface = host.current;
    const field = map.current;
    if (!surface || !field) return;

    let renderer: WebGLRenderer;
    try {
      renderer = new WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" });
    } catch {
      inputs.current.onReady(false);
      return;
    }

    renderer.toneMapping = ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.03;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = PCFShadowMap;
    // Buildings do not move, so reuse their shadow map while couriers travel.
    renderer.shadowMap.autoUpdate = false;
    renderer.shadowMap.needsUpdate = true;
    renderer.domElement.setAttribute("aria-hidden", "true");
    surface.appendChild(renderer.domElement);
    const world = buildWorld(inputs.current.palette);
    const room = new RoomEnvironment();
    const environmentGenerator = new PMREMGenerator(renderer);
    const environment = environmentGenerator.fromScene(room, .08);
    world.scene.environment = environment.texture;
    world.scene.environmentIntensity = .68;
    room.dispose();
    environmentGenerator.dispose();
    const camera = new OrthographicCamera(-1, 1, 1, -1, .1, 310);
    const composer = new EffectComposer(renderer);
    const scenePass = new RenderPass(world.scene, camera);
    const bloomPass = new UnrealBloomPass(new Vector2(1, 1), .25, .32, 1.12);
    const outputPass = new OutputPass();
    composer.addPass(scenePass);
    composer.addPass(bloomPass);
    composer.addPass(outputPass);
    let enhancedLighting = false;
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = !inputs.current.reduced;
    controls.dampingFactor = .08;
    controls.enablePan = false;
    controls.minPolarAngle = .34;
    controls.maxPolarAngle = 1.08;
    controls.minZoom = .78;
    controls.maxZoom = 1.82;
    controls.rotateSpeed = .55;
    controls.zoomSpeed = .8;

    let needsDraw = true;
    function reset() {
      const focusX = (surface?.clientWidth ?? 0) >= 1100 ? -7 : -1;
      camera.position.set(focusX + 48, 62, 91);
      camera.zoom = 1;
      controls.target.set(focusX, 0, 0);
      camera.updateProjectionMatrix();
      controls.update();
      needsDraw = true;
    }
    reset();
    cameraAction.current = (action) => {
      if (action === "reset") { reset(); return; }
      camera.zoom = Math.min(controls.maxZoom, Math.max(controls.minZoom,
        camera.zoom * (action === "closer" ? 1.14 : 1 / 1.14)));
      camera.updateProjectionMatrix();
      controls.update();
      needsDraw = true;
    };

    let width = 0;
    let height = 0;
    function resize() {
      if (!surface) return;
      width = surface.clientWidth;
      height = surface.clientHeight;
      if (!width || !height) return;
      const aspect = width / height;
      const vertical = Math.max(78, 79 / aspect);
      camera.left = -vertical * aspect / 2;
      camera.right = vertical * aspect / 2;
      camera.top = vertical / 2;
      camera.bottom = -vertical / 2;
      camera.updateProjectionMatrix();
      renderer.setPixelRatio(Math.min(window.devicePixelRatio, width < 710 ? 1.4 : 1.65));
      renderer.setSize(width, height, false);
      enhancedLighting = width >= 900 && renderer.capabilities.maxTextureSize >= 4096;
      if (enhancedLighting) {
        composer.setPixelRatio(Math.min(window.devicePixelRatio, 1.3));
        composer.setSize(width, height);
      }
      needsDraw = true;
    }
    const resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(surface);
    resize();

    const raycaster = new Raycaster();
    const pointer = new Vector2();
    let hovered: HTMLElement | null = null;
    let press: { x: number; y: number } | null = null;
    function pick(event: PointerEvent): District | undefined {
      const box = renderer.domElement.getBoundingClientRect();
      if (!box.height || !box.width) return;
      pointer.set(((event.clientX - box.left) / box.width) * 2 - 1, -((event.clientY - box.top) / box.height) * 2 + 1);
      raycaster.setFromCamera(pointer, camera);
      return raycaster.intersectObjects(world.districtsToPick, false)[0]?.object.userData.district;
    }
    function clearHover() {
      hovered?.removeAttribute("data-world-hover");
      hovered = null;
      renderer.domElement.style.cursor = "grab";
    }
    function hover(event: PointerEvent) {
      if (press || event.pointerType !== "mouse" || !field) return;
      const station = pick(event);
      clearHover();
      if (!station) return;
      hovered = field.querySelector<HTMLElement>(`[data-district="${station}"]`);
      hovered?.setAttribute("data-world-hover", "true");
      renderer.domElement.style.cursor = "pointer";
    }
    function start(event: PointerEvent) {
      press = { x: event.clientX, y: event.clientY };
      clearHover();
      renderer.domElement.style.cursor = "grabbing";
    }
    function end(event: PointerEvent) {
      const tap = press && Math.hypot(event.clientX - press.x, event.clientY - press.y) < 6;
      press = null;
      clearHover();
      if (tap) {
        const station = pick(event);
        if (station) inputs.current.onDistrict(station);
      }
    }
    function abandon() { press = null; clearHover(); }

    const canvas = renderer.domElement;
    canvas.addEventListener("pointermove", hover);
    canvas.addEventListener("pointerdown", start);
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointerleave", clearHover);
    canvas.addEventListener("pointercancel", abandon);
    const screen = new Vector3();
    let lastPalette = inputs.current.palette;
    const markers = districtNames.map(id => [id, districtMarker(id)] as const);
    let markedReady = false;
    let lastTraffic = "";

    function place(element: HTMLElement, point: Vector3) {
      screen.copy(point).project(camera);
      element.style.setProperty("--world-left", `${(screen.x + 1) * 50}%`);
      element.style.setProperty("--world-top", `${(1 - screen.y) * 50}%`);
      element.dataset.onScreen = String(Math.abs(screen.x) < 1.08 && Math.abs(screen.y) < 1.08);
    }

    renderer.setAnimationLoop((time) => {
      if (!width || !height || document.hidden) return;
      if (lastPalette !== inputs.current.palette) {
        lastPalette = inputs.current.palette;
        world.applyTheme(lastPalette);
        needsDraw = true;
      }
      const cameraMoved = controls.update();
      camera.updateMatrixWorld();
      for (const [id, point] of markers) {
        const button = field.querySelector<HTMLElement>(`[data-district="${id}"]`);
        if (button) place(button, point);
      }

      for (const beacon of world.beacons) {
        const station = field.querySelector<HTMLElement>(`[data-district="${beacon.district}"]`);
        const state = station?.dataset.workerState;
        const active = state === "working";
        const intensity = active
          ? inputs.current.reduced ? 2.5 : 2.5 + Math.sin(time * .004) * .8
          : state === "offline" || state === "unavailable" ? .12 : .65;
        if (Math.abs(beacon.material.emissiveIntensity - intensity) > .025) {
          beacon.material.emissiveIntensity = intensity;
          needsDraw = true;
        }
      }
      for (const road of world.roadModels) road.highlight.visible = false;
      const carriers = field.querySelectorAll<HTMLElement>("[data-route-from]");
      const traffic: string[] = [];
      world.couriers.forEach((courier, i) => {
        const carrier = carriers[i];
        courier.root.visible = !!carrier;
        if (!carrier) return;
        const from = carrier.dataset.routeFrom as District;
        const to = carrier.dataset.routeTo as District;
        const road = world.roadModels.find(entry => entry.route.includes(from) && entry.route.includes(to) && from !== to);
        const motion = carrier.getAnimations().find(anim => anim.effect?.getComputedTiming().progress !== null);
        const progress = Math.min(1, (motion?.effect?.getComputedTiming().progress ?? 1) / .82);
        const reverse = road && road.route[0] !== from;
        const fraction = inputs.current.reduced ? 1 : progress;
        const position = road?.curve.getPointAt(reverse ? 1 - fraction : fraction) ?? districtMarker(to);
        courier.root.position.copy(position);
        if (road) {
          road.highlight.visible = true;
          const heading = road.curve.getTangentAt(reverse ? 1 - fraction : fraction);
          if (reverse) heading.negate();
          courier.root.rotation.y = Math.atan2(heading.x, heading.z);
        } else {
          courier.root.rotation.y = 0;
        }
        const walking = motion?.playState === "running" && progress < 1 && !inputs.current.reduced;
        const stride = walking ? Math.sin(time * .017) : 0;
        traffic.push(`${from}/${to}/${fraction.toFixed(4)}/${stride.toFixed(3)}`);
        courier.legs[0].rotation.x = stride * .48;
        courier.legs[1].rotation.x = -stride * .48;
        courier.body.position.y = walking ? Math.abs(stride) * .095 : 0;
        place(carrier, position.clone().add(new Vector3(0, 1.65, 0)));
      });

      const trafficKey = traffic.join(";");
      if (needsDraw || cameraMoved || trafficKey !== lastTraffic) {
        if (enhancedLighting) {
          try {
            composer.render();
          } catch {
            // Some graphics drivers do not support the postprocessing targets.
            enhancedLighting = false;
            renderer.setRenderTarget(null);
            renderer.render(world.scene, camera);
          }
        } else {
          renderer.render(world.scene, camera);
        }
        lastTraffic = trafficKey;
        needsDraw = false;
      }
      if (!markedReady) {
        markedReady = true;
        inputs.current.onReady(true);
        setReady(true);
      }
    });

    function lost() {
      renderer.setAnimationLoop(null);
      inputs.current.onReady(false);
      setReady(false);
    }
    canvas.addEventListener("webglcontextlost", lost);

    return () => {
      renderer.setAnimationLoop(null);
      clearHover();
      resizeObserver.disconnect();
      controls.dispose();
      canvas.removeEventListener("pointermove", hover);
      canvas.removeEventListener("pointerdown", start);
      canvas.removeEventListener("pointerup", end);
      canvas.removeEventListener("pointerleave", clearHover);
      canvas.removeEventListener("pointercancel", abandon);
      canvas.removeEventListener("webglcontextlost", lost);
      const geometries = new Set<BufferGeometry>();
      const materials = new Set<Material>();
      world.scene.traverse(node => {
        const mesh = node as Mesh;
        if (!mesh.isMesh) return;
        geometries.add(mesh.geometry);
        for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) materials.add(material);
      });
      geometries.forEach(geometry => geometry.dispose());
      materials.forEach(material => material.dispose());
      world.tileMap.dispose();
      bloomPass.dispose();
      outputPass.dispose();
      scenePass.dispose();
      composer.dispose();
      environment.dispose();
      renderer.dispose();
      canvas.remove();
    };
  }, [map]);

  return <>
    <div ref={host} className="world-canvas" />
    {ready && <div className="camera-tools" aria-label="3D camera controls">
      <button type="button" className="hud-button" onClick={() => cameraAction.current("closer")} aria-label="Zoom in">+</button>
      <button type="button" className="hud-button" onClick={() => cameraAction.current("farther")} aria-label="Zoom out">−</button>
      <button type="button" className="hud-button" onClick={() => cameraAction.current("reset")}>Reset view</button>
      <span className="camera-hint">Drag to orbit</span>
    </div>}
  </>;
}
