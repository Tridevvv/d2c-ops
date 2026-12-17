import {
  AmbientLight, BoxGeometry, BufferGeometry, CanvasTexture, CatmullRomCurve3, Color, CylinderGeometry,
  DirectionalLight, DoubleSide, Float32BufferAttribute, Fog, Group, HemisphereLight,
  InstancedMesh, Mesh, MeshBasicMaterial, MeshStandardMaterial, Object3D, PlaneGeometry, RepeatWrapping, Scene,
  SphereGeometry, TorusGeometry, Vector3,
} from "three";
import type { Material } from "three";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
import type { Theme } from "./themes";

export type District = "supervisor" | "shopify" | "backend" | "order" | "operator" | "support";
export type Route = [District, District];

const districts: Record<District, { x: number; z: number; y: number; signal: string }> = {
  supervisor: { x: -31, z: -7, y: 16, signal: "#78f0dc" },
  shopify: { x: -10, z: -25, y: 10, signal: "#a6ec86" },
  backend: { x: -11, z: 20, y: 14, signal: "#82b2ff" },
  order: { x: 12, z: -11, y: 10, signal: "#ffc186" },
  support: { x: 5, z: 15, y: 10, signal: "#72d8ff" },
  operator: { x: 31, z: 17, y: 13, signal: "#e8a1df" },
};

const routes: Route[] = [
  ["supervisor", "shopify"], ["supervisor", "backend"],
  ["shopify", "order"], ["backend", "order"], ["order", "operator"], ["shopify", "support"], ["support", "operator"], ["support", "supervisor"], ["supervisor", "order"], ["order", "support"],
];

const address = (district: District) => {
  const { x, z } = districts[district];
  return new Vector3(x, .24, z + 3.9);
};

function street([from, to]: Route) {
  const a = address(from);
  const b = address(to);
  return new CatmullRomCurve3([a, new Vector3(a.x + (b.x - a.x) * .42, .24, a.z),
    new Vector3(a.x + (b.x - a.x) * .62, .24, b.z), b]);
}

function ribbon(curve: CatmullRomCurve3, width: number, y: number) {
  const parts: number[] = [];
  const indices: number[] = [];
  for (let i = 0; i <= 44; i++) {
    const point = curve.getPointAt(i / 44);
    const tangent = curve.getTangentAt(i / 44);
    const side = new Vector3(-tangent.z, 0, tangent.x).multiplyScalar(width / 2);
    parts.push(point.x + side.x, y, point.z + side.z, point.x - side.x, y, point.z - side.z);
    if (i) {
      const n = i * 2;
      indices.push(n - 2, n - 1, n, n - 1, n + 1, n);
    }
  }
  const geo = new BufferGeometry();
  geo.setAttribute("position", new Float32BufferAttribute(parts, 3));
  geo.setIndex(indices);
  geo.computeVertexNormals();
  return geo;
}

export type CourierModel = ReturnType<typeof createCourier>;

function createCourier(add: Parts["mesh"], standard: Parts["standard"], shapes: Parts["shapes"]) {
  const root = new Group();
  const body = new Group();
  root.add(body);
  const suit = standard("#1c4356", .55, .32);
  const metal = standard("#698597", .38, .54);
  const glow = standard("#9dfcff", .35, .12, 1.6);
  const visor = standard("#0c2839", .16, .45);
  const dark = standard("#101a28", .51, .35);
  const cargo = standard("#eca56b", .46, .42, .2);
  const box = (parent: Group, material: Material, size: number[], pos: number[]) =>
    add(parent, shapes.box, material, size, pos);

  box(body, suit, [.66, .77, .4], [0, 1.56, 0]);
  box(body, metal, [.5, .15, .42], [0, 1.12, 0]);
  add(body, shapes.sphere, metal, [.68, .65, .63], [0, 2.12, .03]);
  add(body, shapes.sphere, visor, [.58, .32, .32], [0, 2.13, .29]);
  box(body, glow, [.36, .043, .04], [0, 2.14, .47]);
  box(body, suit, [.49, .65, .27], [0, 1.55, -.31]);
  box(body, glow, [.29, .09, .06], [0, 1.68, -.47]);
  const legs = [-1, 1].map(side => {
    const leg = new Group();
    leg.position.set(side * .19, 1.15, 0);
    body.add(leg);
    box(leg, suit, [.22, .58, .25], [0, -.28, 0]);
    box(leg, metal, [.22, .43, .23], [0, -.76, 0]);
    box(leg, dark, [.29, .17, .43], [0, -1.02, .1]);
    box(body, metal, [.2, .42, .21], [side * .42, 1.53, .14]);
    const forearm = box(body, suit, [.2, .42, .23], [side * .41, 1.39, .37]);
    forearm.rotation.x = Math.PI / 3;
    return leg;
  });
  box(body, cargo, [.54, .43, .45], [0, 1.46, .48]);
  box(body, glow, [.4, .05, .04], [0, 1.47, .71]);
  box(body, metal, [.08, .44, .48], [0, 1.46, .48]);
  root.visible = false;
  return { root, body, legs };
}

function createParts() {
  const shapes = { box: new BoxGeometry(1, 1, 1), round: new CylinderGeometry(.5, .5, 1, 24),
    sphere: new SphereGeometry(.5, 18, 14), cone: new CylinderGeometry(.12, .5, 1, 18),
    shell: new RoundedBoxGeometry(1, 1, 1, 1, .065) };
  const staticParts = new Map<Material, { size: number[]; pos: number[]; yaw: number }[]>();
  const materials = new Map<string, MeshStandardMaterial>();
  function standard(color: string, roughness = .62, metalness = .24, emission = 0) {
    const key = [color, roughness, metalness, emission].join("/");
    let material = materials.get(key);
    if (!material) {
      material = new MeshStandardMaterial({ color, roughness, metalness,
        emissive: emission ? new Color(color) : 0, emissiveIntensity: emission });
      materials.set(key, material);
    }
    return material;
  }
  function mesh(parent: Object3D, shape: BufferGeometry, material: Material, size: number[], pos: number[]) {
    const piece = new Mesh(shape, material);
    piece.scale.set(size[0], size[1], size[2]);
    piece.position.set(pos[0], pos[1], pos[2]);
    piece.receiveShadow = true;
    parent.add(piece);
    return piece;
  }
  function tile(material: Material, size: number[], pos: number[], yaw = 0) {
    const blocks = staticParts.get(material) ?? [];
    blocks.push({ size, pos, yaw });
    staticParts.set(material, blocks);
  }
  function flush(parent: Object3D) {
    const temp = new Object3D();
    for (const [material, blocks] of staticParts) {
      const batch = new InstancedMesh(shapes.box, material, blocks.length);
      batch.receiveShadow = true;
      blocks.forEach(({ size, pos, yaw }, i) => {
        temp.scale.set(size[0], size[1], size[2]);
        temp.position.set(pos[0], pos[1], pos[2]);
        temp.rotation.y = yaw;
        temp.updateMatrix();
        batch.setMatrixAt(i, temp.matrix);
      });
      parent.add(batch);
    }
  }
  return { shapes, standard, mesh, tile, flush };
}
type Parts = ReturnType<typeof createParts>;

function districtsArtwork(scene: Scene, parts: Parts) {
  const { standard, mesh, tile, shapes } = parts;
  const frame = standard("#86a7b2", .38, .38);
  const shell = standard("#456473", .42, .24);
  const dark = standard("#233c4e", .67, .18);
  const base = standard("#43606c", .67, .17);
  const window = standard("#f5bd7c", .39, .18, .38);
  const green = standard("#42856d", .7, .05);
  const targets: Mesh[] = [];

  for (const [name, { x, z, y, signal }] of Object.entries(districts)) {
    const station = new Group();
    station.position.set(x, 0, z);
    scene.add(station);
    const glow = standard(signal, .34, .18, .84);
    const add = (material: Material, size: number[], pos: number[], geometry: BufferGeometry = shapes.box) => {
      const piece = mesh(station, geometry, material, size, pos);
      piece.castShadow = size[1] > .9;
      return piece;
    };
    add(base, [10.8, .4, 9.8], [0, .18, 0], shapes.shell);
    add(dark, [9.9, .36, 8.6], [0, .48, 0]);
    for (const side of [-1, 1]) {
      add(glow, [.055, .035, 7.9], [side * 5.12, .39, 0]);
      add(green, [1.1, .62, 1.2], [side * 4.3, .94, 2.8], shapes.sphere);
      add(frame, [.66, .28, 1.16], [side * 4.3, .7, 2.8], shapes.shell);
    }

    switch (name as District) {
      case "supervisor": {
        add(shell, [6.5, 2.7, 5.6], [0, 1.88, 0], shapes.shell);
        add(glow, [5.1, .1, .11], [0, 2.93, 2.83]);
        for (let pane = -3; pane <= 3; pane++) add(window, [.52, 1.32, .13], [pane * .76, 1.92, 2.84]);
        add(frame, [5.1, 9.5, 4.1], [0, 6.9, 0], shapes.cone);
        add(standard("#206578", .26, .24), [3.15, 10.4, 2.6], [0, 7.6, 0], shapes.shell);
        add(glow, [.66, 9.5, .12], [0, 7.55, 1.324]);
        for (let n = 0; n < 7; n++) {
          add(frame, [3.4, .12, 2.8], [0, 4 + n * 1.1, 0]);
          for (const side of [-1, 1]) add(glow, [.38, .65, .08], [side * 1.06, 4.35 + n * 1.1, 1.34]);
        }
        add(shell, [5, 1.1, 5], [0, 12.1, 0], shapes.round);
        add(glow, [5.16, .11, 5.16], [0, 12.6, 0], shapes.round);
        add(frame, [2.25, 2.6, 2.25], [0, 13.5, 0], shapes.cone);
        add(glow, [.19, 2.4, .19], [0, 15.15, 0], shapes.round);
        break;
      }
      case "shopify": {
        add(shell, [7.8, 4, 5.3], [0, 2.54, -.55], shapes.shell);
        add(standard("#4a9270", .24, .21), [7.9, 2.8, 5.1], [0, 4.95, -.55], shapes.sphere);
        for (let rib = -3; rib <= 3; rib++) {
          const brace = add(frame, [5.7, 5.7, .12], [rib * 1.0, 3.7, -.55], new TorusGeometry(.5, .014, 7, 20, Math.PI));
          brace.rotation.y = Math.PI / 2;
        }
        add(glow, [7.6, .12, .11], [0, 4.43, 2.15]);
        for (let pane = -3; pane <= 3; pane++) {
          add(window, [.68, 2.55, .13], [pane * .99, 2.55, 2.16]);
          add(frame, [.07, 2.65, .22], [pane * .99 + .42, 2.55, 2.19]);
        }
        for (const side of [-1, 1]) {
          add(base, [1.8, .55, 2.1], [side * 3.18, .79, 3.04]);
          add(glow, [.8, .62, .82], [side * 3.18, 1.24, 3.04]);
        }
        break;
      }
      case "backend": {
        for (const side of [-1, 1]) {
          const height = side === 1 ? 11.4 : 8.1;
          add(standard("#2e4a74", .43, .16), [3.15, height, 4.7], [side * 2.27, height / 2 + .5, -.6], shapes.shell);
          add(frame, [3.37, .4, 4.92], [side * 2.27, height + .55, -.6]);
          for (let floor = 2; floor < height; floor += .85) {
            add(glow, [2.55, .21, .09], [side * 2.27, floor, 1.78]);
            add(frame, [2.72, .09, .13], [side * 2.27, floor - .17, 1.82]);
            add(glow, [.1, .21, 3.15], [side * 3.85, floor, -.6]);
          }
          add(frame, [.16, 1.7, .16], [side * 2.27, height + 1.1, -.77], shapes.round);
        }
        add(shell, [2.05, 4, 4.5], [0, 2.5, -.35]);
        add(glow, [1.3, .48, .15], [0, 3.16, 1.95]);
        break;
      }
      case "order": {
        add(standard("#6e645a", .56, .16), [8.5, 4.05, 5.6], [0, 2.56, -.78], shapes.shell);
        for (let bay = -1; bay <= 1; bay++) {
          const roof = add(frame, [2.85, 1.34, 5.1], [bay * 2.78, 4.92, -.78]);
          roof.rotation.x = -.2;
          add(glow, [2.18, .15, .1], [bay * 2.78, 4.1, 2.08]);
          add(dark, [1.75, 2.1, .12], [bay * 2.78, 1.68, 2.09]);
          for (let slat = 0; slat < 5; slat++) add(frame, [1.55, .06, .2], [bay * 2.78, 1 + slat * .32, 2.16]);
        }
        add(frame, [7.8, .35, 1.22], [0, .73, 3.05]);
        for (let crate = -2; crate <= 2; crate++) add(window, [.66, .47 + Math.abs(crate) * .11, .64], [crate * 1.1, 1.05, 3.3]);
        for (const side of [-1, 1]) add(glow, [.09, .12, 4.3], [side * 4.28, 3.8, -.89]);
        break;
      }
      case "support": {
        const glass = standard("#226783", .22, .35);
        add(glass, [7.6, 7, 5.9], [0, 4.04, -.5], shapes.shell);
        for (let floor = 2; floor < 7; floor += 1.15) {
          add(frame, [7.9, .19, 6.1], [0, floor, -.5]);
          for (const pane of [-2.5, 0, 2.5]) {
            add(glow, [1.75, .66, .09], [pane, floor + .55, 2.5]);
          }
        }
        add(frame, [8.2, .42, 6.3], [0, 7.65, -.5], shapes.shell);
        add(glow, [4.1, 2.8, .52], [0, 9.05, 0], shapes.shell);
        add(dark, [2.7, .3, .55], [0, 9.45, .04]);
        add(dark, [1.8, .3, .55], [-.38, 8.8, .04]);
        add(glow, [1.8, 2.1, .18], [0, 1.58, 2.53]);
        break;
      }
      case "operator": {
        add(standard("#7a627c", .51, .2), [7.8, 4.7, 6.7], [0, 2.81, -.42], shapes.round);
        add(glow, [7.91, .12, 6.83], [0, 5.18, -.42], shapes.round);
        add(standard("#a676a7", .3, .22, .11), [6.35, 4.9, 5.8], [0, 5.6, -.42], shapes.sphere);
        for (let i = 0; i < 8; i++) {
          const angle = i * Math.PI / 4;
          add(frame, [.24, 4.6, .24], [Math.sin(angle) * 3.72, 2.79, Math.cos(angle) * 3.18 - .42], shapes.round);
          const band = add(frame, [6.51, 6.51, 6.51], [0, 5.1, -.42],
            new TorusGeometry(.5, .012, 7, 26, Math.PI));
          band.rotation.y = angle;
        }
        add(glow, [1.3, 2.58, .18], [0, 2.04, 3.0]);
        add(frame, [.13, 2.8, .13], [0, 8.6, -.42], shapes.round);
        add(glow, [.38, .4, .38], [0, 10, -.42], shapes.sphere);
        for (const side of [-1, 1]) add(glow, [.15, 1.4, .15], [side * 2.1, 1.25, 3.55]);
        for (let stair = 0; stair < 4; stair++) add(frame, [3.6 - stair * .25, .15 + stair * .11, .45],
          [0, .52 + stair * .04, 4.63 - stair * .37]);
        break;
      }
    }
    const target = new Mesh(shapes.box, new MeshBasicMaterial({ visible: false }));
    target.position.set(x, Math.min(y / 2, 7), z);
    target.scale.set(9, Math.min(y, 15), 8.9);
    target.userData.district = name;
    scene.add(target);
    targets.push(target);
    for (const offset of [-5.95, 5.95]) {
      tile(frame, [.09, .96, .09], [x + offset, .5, z + 4.9]);
      tile(glow, [.15, .12, .15], [x + offset, 1.03, z + 4.9]);
    }
  }
  return targets;
}

export function buildWorld(theme: Theme) {
  const scene = new Scene();
  const fog = new Fog(theme.background, 88, 173);
  scene.fog = fog;
  scene.background = new Color(theme.background);
  const parts = createParts();
  const { shapes, standard, tile, mesh } = parts;
  const ground = new MeshStandardMaterial({ color: theme.ground, roughness: .84, metalness: .25 });
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const context = canvas.getContext("2d");
  if (context) {
    context.fillStyle = "#ebebeb";
    context.fillRect(0, 0, 128, 128);
    for (let i = 0; i < 950; i++) {
      const shade = Math.floor(157 + Math.abs(Math.sin(i * 7.73)) * 97);
      context.fillStyle = `rgba(${shade}, ${shade}, ${shade}, .38)`;
      context.fillRect(i * 17.93 % 128, i * 29.37 % 128, 1.4, 1.1);
    }
    context.strokeStyle = "#aaaaaa";
    context.strokeRect(.5, .5, 127, 127);
    context.strokeRect(7.5, 7.5, 113, 113);
  }
  const tileMap = new CanvasTexture(canvas);
  tileMap.wrapS = tileMap.wrapT = RepeatWrapping;
  const paving = new MeshStandardMaterial({ color: theme.tile, roughness: .66, metalness: .18, map: tileMap });
  const streetMat = new MeshStandardMaterial({ color: theme.street, roughness: .55, side: DoubleSide });
  const edge = new MeshBasicMaterial({ color: theme.accent, side: DoubleSide });
  const coldEdge = new MeshBasicMaterial({ color: "#375c68", side: DoubleSide });
  const damp = standard("#0c232e", .45, .5);
  const skyline = [standard("#254152", .58, .17), standard("#354f66", .49, .22),
    standard("#335654", .42, .22), standard("#4c4a59", .6, .16)];
  const lit = standard("#89cde3", .47, .15, .42);
  const amber = standard("#d0a174", .48, .1, .5);

  tile(ground, [106, 1.1, 83], [0, -.57, 0]);
  tile(damp, [360, 1.4, 360], [0, -2.6, 0]);
  for (let x = -48; x < 48; x += 8) {
    for (let z = -39; z < 40; z += 7) tile(paving, [7.94, .05, 6.94], [x, 0, z]);
  }
  for (let x = -62; x <= 61; x += 6.4) {
    for (let z = -58; z <= 59; z += 6.8) {
      if (Math.abs(x) < 44 && Math.abs(z) < 37) continue;
      if (Math.abs(x) > 57 && z > 28) continue;
      const offset = Math.abs(Math.sin(x * 1.41 + z * .6));
      const variation = Math.abs(Math.cos(x * .73 - z * 1.55));
      const h = 1.2 + offset * (z < 15 ? (variation > .76 ? 18 : 11) : 3.2);
      const width = 2.3 + variation * 2.65;
      const depth = 2.7 + offset * 1.9;
      const structure = skyline[Math.min(3, Math.floor(variation * 4))];
      tile(structure, [width, h, depth], [x, h / 2 - 1.6, z]);
      tile(damp, [width + .18, .16, depth + .18], [x, h - 1.53, z]);
      tile(structure, [width * .53, .45, depth * .58], [x - .3, h - 1.3, z]);
      if (variation > .71) {
        tile(amber, [.1, 1.15, .1], [x - .3, h - .51, z]);
        tile(lit, [width * .65, .09, .08], [x, h - 1.32, z + depth / 2]);
      }
      for (let floor = .3; floor < h - 1.8; floor += 1.2) {
        const glass = (Math.sin(floor * 2.1 + x) > 0.25) ? amber : lit;
        tile(glass, [width * .65, .075, .08], [x, floor, z + depth / 2]);
        if (variation > .35) tile(glass, [.08, .075, depth * .7], [x + width / 2, floor, z]);
      }
    }
  }
  for (const [x, z] of [[-33, -24], [-30, 22], [5, 29], [25, -27], [35, -6], [-5, 0]]) {
    tile(damp, [3.8, .24, 2.4], [x, .13, z]);
    for (let plant = -1; plant <= 1; plant++) {
      mesh(scene, shapes.sphere, standard("#3b7667", .8), [1.2, .78, 1.28],
        [x + plant * 1.1, .54 + Math.abs(plant) * -.11, z]);
    }
  }

  const districtsToPick = districtsArtwork(scene, parts);
  const roadModels = routes.map((route) => {
    const curve = street(route);
    scene.add(new Mesh(ribbon(curve, 3.55, .14), coldEdge));
    scene.add(new Mesh(ribbon(curve, 3.16, .154), streetMat));
    const highlight = new Mesh(ribbon(curve, 3.68, .149), edge);
    highlight.visible = false;
    scene.add(highlight);
    for (let i = 2; i < 26; i++) {
      const pt = curve.getPointAt(i / 27);
      const tangent = curve.getTangentAt(i / 27);
      tile(i % 4 === 0 ? amber : lit, [.075, .014, .79], [pt.x, .175, pt.z], Math.atan2(tangent.x, tangent.z));
    }
    return { route, curve, highlight };
  });

  const couriers = Array.from({ length: 2 }, () => {
    const courier = createCourier(mesh, standard, shapes);
    scene.add(courier.root);
    return courier;
  });

  parts.flush(scene);
  const ambient = new HemisphereLight(theme.light, "#3c5162", 2.25);
  const key = new DirectionalLight("#ffdeb5", 2.25);
  key.position.set(17, 38, 20);
  key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024);
  Object.assign(key.shadow.camera, { left: -49, right: 49, top: 40, bottom: -40, near: 1, far: 90 });
  key.shadow.bias = -.001;
  key.shadow.normalBias = .075;
  const fill = new DirectionalLight(theme.accent, .65);
  fill.position.set(-28, 12, -18);
  scene.add(ambient, key, fill, new AmbientLight("#c1d7fc", .32));

  function applyTheme(palette: Theme) {
    (scene.background as Color).set(palette.background);
    fog.color.set(palette.background);
    ground.color.set(palette.ground);
    paving.color.set(palette.tile);
    streetMat.color.set(palette.street);
    edge.color.set(palette.accent);
    fill.color.set(palette.accent);
    ambient.color.set(palette.light);
  }
  return { scene, districtsToPick, roadModels, couriers, applyTheme, tileMap };
}

export function districtMarker(id: District) {
  const { x, z } = districts[id];
  return new Vector3(x, .65, z + 4.8);
}
