---
name: d2c-agent-city
description: Improve the Godot 4.8 Agent City graphics, character animation, scene architecture, asset integration, optimization and Web export while preserving D2C Ops security and live agent state.
---

# D2C Agent City

Project-specific guidance adapted from the reviewed awesome-gamedev-agent-skills
catalog. See [review and attribution](../../../docs/agent-city/gamedev-skills-review.md).

## Work within the existing architecture

- Use Godot 4.8 and the Compatibility renderer for browser delivery. Keep the
  single-threaded Web export and its existing Next.js bridge.
- Inspect apps/agent-city/city.gd, city_geometry.gd, main.tscn and the dashboard
  bridge before editing. Preserve district selection, state updates and projected
  labels. The backend remains authoritative for workers, cases and handoffs.
- Use reusable PackedScenes for districts, characters and props. Keep assets,
  visual state and backend data translation separate. Change one representative
  district and character first to validate the art direction.

## Art and assets

- Aim for a cohesive futuristic city with readable silhouettes, distinct
  department buildings, restrained emissive accents, consistent scale and
  camera-readable signage. Choose a hero character and building before scaling.
- Use physically consistent materials, baked details and simple lighting.
  Compatibility rendering excludes advanced effects such as SDFGI, SSIL,
  screen-space reflections and volumetric fog. Prefer lightweight geometry,
  atlases, baked lighting where useful and emissive accents.
- Prefer reviewed embedded GLB geometry and raster textures. Check scale,
  orientation, pivots, skeleton, animation clips, UVs, collision needs and
  material count before import. Keep source/license evidence and SHA-256 in
  docs/agent-city/asset-manifest.json. Place Godot assets in apps/agent-city/assets.
- Review each asset source/license, file format and contents before importing.
  No executable plugins, embedded scripts, remote references or unreviewed
  installers. Do not use production orders or customer information as test data.
  Run the asset gate before opening new assets in Godot.

## Character movement and animation

- Use AnimationPlayer and AnimationTree for reusable idle, walk, carry and
  work clips. Choose one owner for each property so tweens and animations do
  not compete. Use actual worker or handoff status to drive transitions.
- Follow district routes and interpolate visual movement. Pool frequently
  spawned couriers or effects only when profiling supports it. Visual arrival,
  animation completion and simulated NPC activity must never acknowledge a
  task, approve a reply or trigger a privileged backend action.
- Represent idle, active, waiting for approval, failed and offline states
  visibly. Avoid inventing work when a worker is idle.

## Verification

- Run python scripts/check_agent_city_assets.py from the repository root.
- Run a headless Godot import and inspect the output for script, shader and
  resource errors even if the exit status is successful.
- Export using the existing Godot Web procedure in README.md. Test in the
  dashboard with synthetic orders. Verify selection, resize, camera controls,
  state transitions, handoffs and approval behavior.
- Profile draw calls, frame time, memory and Web export size before optimizing.
  Test smaller screens and an ordinary browser with Compatibility rendering.
- Preserve authentication, authorization, CSRF checks and CSP. Never add secrets,
  customer data, external telemetry or public backend access to the Godot scene.
