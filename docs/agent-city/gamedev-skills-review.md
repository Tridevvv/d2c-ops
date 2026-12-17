# Game development skill security review

Source: [awesome-gamedev-agent-skills, pinned revision](https://github.com/gamedev-skills/awesome-gamedev-agent-skills/tree/70affc740b0922045f13f673e582c9605b3e7069).
Reviewed 2026-12-16. The source is a catalog of development guidance, templates
and tools rather than a licensed collection of finished city and character models.

## Selected guidance

| Upstream skill | Local application |
| --- | --- |
| game-visuals | Cohesive city art direction, silhouettes, materials and lighting |
| create-game-assets | Asset provenance, consistent scale, embedded GLB pipeline |
| godot-animation | AnimationPlayer, AnimationTree and state-driven character animation |
| godot-3d-essentials | Compatibility renderer, camera, materials and lighting |
| godot-nodes-scenes | Reusable district, prop and character scenes |
| game-ai | Visual movement and state transitions driven by existing backend events |
| performance-optimization | Measure frame time, draw calls and memory before optimizing |
| godot-export | Headless validation and existing Godot 4.8 Web export |
| web-game-playtest | Synthetic browser test scenarios and inspection of errors |

The local skill paraphrases these instructions for D2C Ops. It is activated
through the root AGENTS.md for relevant development tasks.

## Security decisions

| Finding | Decision |
| --- | --- |
| The README recommends a broad, unpinned npx skills installer. | Avoid installer execution and automatic upstream updates. Use a pinned, manually reviewed subset of written guidance. |
| The upstream router explicitly treats outside data as untrusted. | Preserve that trust boundary and the project's own instructions. |
| Image helpers decode local files and use Pillow. Browser helpers can capture screenshots, videos and logs. | Exclude upstream helpers, dependencies, browser recording and executable examples. |
| Imported assets can include active content, remote references or unverified licenses. | Use approved source assets, a SHA-256 inventory and embedded GLB resources. |
| Agent City represents real backend activity. | Keep visual animations read-only with respect to business approvals and runtime state. Preserve existing security controls. |

This was a static review of selected skill instructions, licensing and relevant
helpers. No upstream executable was run. The remaining catalog, transitive
dependencies and third-party asset packs have not been comprehensively audited.
This review is not a vulnerability scan or certification of the entire upstream
repository. No external asset pack, model, script, runtime plugin or dependency
was imported.

## Asset import workflow

1. Obtain the source and license for each proposed asset. Inspect the actual
   file, including geometry, materials, animation, extensions and embedded data.
   Prefer isolated inspection with updated tools and synthetic data.
2. Use the relevant source asset directory in the manifest. Record its source,
   license, reviewed SHA-256 and approved status. The three existing dashboard
   images are grandfathered by exact inventory, with provenance still pending.
   Verify their rights before public release.
3. Run `python scripts/check_agent_city_assets.py`. CI checks permitted source
   extensions, manifest coverage, hashes, symlinks and URI references in GLB JSON.
   Generated Godot import sidecars are outside this source-asset check. Review
   import configuration and Godot-generated output separately.
4. Review the PR diff and verify the Web export and security controls with
   synthetic data. Keep the backend, credentials and customer records private.

The gate checks inventory consistency, not malware, licensing authenticity or
the safety of binary parsers. Any future upstream update or helper installation
requires a fresh review of the proposed changes.

## Attribution

The adapted local guidance is derived from the pinned upstream catalog,
licensed under Apache-2.0. The upstream [license](upstream-LICENSE.txt) and
[notice](upstream-NOTICE.txt) are retained. Individual third-party assets require
their own license evidence.
