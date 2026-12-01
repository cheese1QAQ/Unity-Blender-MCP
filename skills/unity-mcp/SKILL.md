---
name: unity-mcp
description: >-
  Use this skill when controlling the Unity Editor via CoplayDev/unity-mcp (MCP for Unity v10.x):
  manipulating scenes and GameObjects, batching edits with batch_execute, authoring/validating C#
  scripts, activating optional tool groups (vfx/animation/ui/testing/profiling/asset_gen),
  capturing Unity screenshots, or transferring models from Blender via blender_bridge.
---

# MCP for Unity (`CoplayDev/unity-mcp`) Guide

`CoplayDev/unity-mcp` connects AI agents to a running Unity Editor (Unity 2021.3 LTS – 6.x) with 50 structured tools organized into on-demand **Tool Groups**.

For the full group-to-tool catalog, read [tool-groups.md](./references/tool-groups.md).

## 1. Setup & Session Initialization

- **Unity UPM install URL**: `https://github.com/CoplayDev/unity-mcp.git?path=/MCPForUnity#main` (or OpenUPM `com.coplaydev.unity-mcp`).
- **Default local HTTP endpoint**: `http://127.0.0.1:8081/mcp` (configured in `Window -> MCP for Unity`).
- **Multi-instance routing**: If multiple Unity Editors are open, call `set_active_instance` first so mutations hit the intended project.
- **Check initial state**: Start with `manage_scene(action="get_active")` and `read_console(types=["error", "warning"])` before making changes.

## 2. Activate Tool Groups On Demand (`manage_tools`)

Only the `core` group (~25 tools) is enabled by default to preserve prompt tokens and routing accuracy. When a task requires specialized domains, activate only the group(s) needed and deactivate unused ones afterward:

- Inspect groups: `manage_tools(action="list_groups")`
- Activate a group: `manage_tools(action="activate", group="vfx")` (valid groups: `core`, `animation`, `ui`, `vfx`, `scripting_ext`, `testing`, `probuilder`, `profiling`, `docs`, `asset_gen`)
- Sync after changing toggles in Unity GUI: `manage_tools(action="sync")`
- Reset to `core` only: `manage_tools(action="reset")`

## 3. Core Workflows & High-Leverage Patterns

### Batch Multi-Object Operations (`batch_execute`)
Never loop 10+ separate `manage_gameobject` or `manage_material` calls when commands are independent — combine up to 25 commands (hard max 100) into a single `batch_execute(commands=[{"tool": ..., "params": ...}], fail_fast=True)` call for 10–100× faster execution.

### Safe C# Script Editing & Compilation
1. Create or patch scripts using `create_script` / `apply_text_edits` (or `manage_script`).
2. Run `validate_script` (Roslyn validation when available) before forcing compilation.
3. Call `refresh_unity(scope="scripts", compile="request")` to compile.
4. **Domain Reload rule**: Compiling scripts reloads Unity's AppDomain and temporarily drops the MCP bridge for 2–15 seconds. Wait for readiness and always inspect compiler errors via `read_console(types=["error"])` (or `Editor.log` if using `Unity-Blender-MCP`).

### Visual Verification (`manage_camera`)
- Capture the scene or game view directly via `manage_camera(action="screenshot", capture_source="game_view"|"scene_view", max_resolution=1280, include_image=True)`.
- Pass `view_target`, `view_position`, or `view_rotation` to inspect specific props or lighting angles without mutating scene cameras.

### One-Call Blender -> Unity Handoff (`blender_bridge`)
`CoplayDev/unity-mcp` v10+ includes a built-in **`blender_bridge`** tool (in the `asset_gen` group) that speaks directly to `ahujasid/mcp-for-blender`'s socket (`127.0.0.1:9876`):
1. Activate group: `manage_tools(action="activate", group="asset_gen")`.
2. Check connection: `blender_bridge(action="status")`.
3. Export from Blender, import into Unity, normalize size, attach looping `AnimatorController`, save Prefab, and optionally add Bloom in **one call**:
   ```json
   {
     "action": "import_model",
     "object_names": ["HeroProp"],
     "format": "glb",
     "target_size": 2.0,
     "position": [0, 0, 0],
     "apply_modifiers": true,
     "auto_animate": true,
     "save_prefab": true,
     "output_folder": "Assets/Models/Generated"
   }
   ```
   - Use `format="glb"` by default (preserves PBR materials, emission, skins, shape keys, and animation). Use `format="fbx"` + `animation_type="humanoid"|"generic"` only when Unity's FBX rig pipeline is explicitly required.
   - Set `apply_modifiers=false` for skinned meshes / rigs / shape keys!
4. Eyeball fidelity side-by-side: `blender_bridge(action="compare_screenshot", game_object="HeroProp")` composites Blender viewport (left) and Unity framed shot (right).

## 4. Operational Guardrails

- **Always save before scene switches or Play Mode**: Call `manage_scene(action="save")` so dirty scenes never trigger blocking Unity modal dialogs.
- **Avoid writing temp screenshots to `Assets/`**: Write temporary verification images to `Temp/` or `Library/`, or use `manage_camera(..., include_image=True)`.
- **Keep Play Mode edits clean**: Edits made while `manage_editor` is in Play Mode are discarded upon exiting Play Mode unless explicitly intended for runtime testing.
- **Use `docs` group for unknown Unity 6 APIs**: Activate `docs` (`unity_reflect`, `unity_docs`) instead of guessing obsolete Unity 2021 vs. Unity 6 APIs (e.g., `Rigidbody.linearVelocity` vs. `velocity`, `FindFirstObjectByType` vs. `FindObjectOfType`).
