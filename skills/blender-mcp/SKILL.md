---
name: blender-mcp
description: >-
  Use this skill when controlling Blender via modern Blender MCP servers — including
  ahujasid/mcp-for-blender v2.1+ (direct MCP or Unity-Blender-MCP's blender_live_*),
  seehiong/blender-mcp-bridge (HTTP Streamable MCP), or headless Blender CLI scripts —
  for 3D modeling, procedural materials, visual multi-angle inspection, and Unity export.
---

# Modern Blender MCP Workflow Guide

This skill applies to both direct **MCP for Blender (`ahujasid/mcp-for-blender` v2.1+)**, **HTTP Streamable Blender bridges (`seehiong/blender-mcp-bridge`)**, and **`Unity-Blender-MCP`'s `blender_live_*` / `blender_run_script`** tools.

## 1. Setup & Connection Verification

- **Install / upgrade `mcp-for-blender` v2.1+ addon**:
  - One-liner: `uvx mcp-for-blender install-addon` (or `uvx mcp-for-blender setup`), then enable **Interface: MCP for Blender** in `Edit -> Preferences -> Add-ons`.
  - Default Blender socket: `127.0.0.1:9876` (shared cleanly by `mcp-for-blender`, `Unity-Blender-MCP`, and `CoplayDev/unity-mcp`'s `blender_bridge`).
- **Session start checklist**:
  1. Direct MCP: call `get_addon_status()` + `get_scene_info()`.
  2. Via `Unity-Blender-MCP`: call `blender_live_list_tools()` + `blender_live_get_scene_info()`.
  3. Via HTTP bridge (e.g., `blender-mcp-bridge` on `http://127.0.0.1:8008/mcp/`): call `blender_live_list_tools()` to discover all typed modeling/material/3D-print tools, then invoke them with `blender_live_call`.

## 2. Critical `bpy` Safety Rules (Blender 4.x & 5.x)

Never assume English UI names or Blender 3.x APIs when running scripts inside a user's live Blender:

1. **Look up shader & geometry nodes by `type`, NEVER by localized `name`**:
   ```python
   bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
   ```
   *(Chinese/Japanese/German Blender localizes `"Principled BSDF"` to `"原理化 BSDF"` etc., breaking `nodes["Principled BSDF"]`!)*
2. **Query live APIs & node sockets instead of guessing**:
   - Use `bpy_api_lookup` / `blender_live_api_lookup(query="bpy.ops.mesh.primitive_cube_add")` or `"ShaderNodeTexSky.sky_type"` to inspect exact properties and enum identifiers for the user's installed Blender version (especially Blender 4.2–5.3 changes like `EEVEE_NEXT` vs `BLENDER_EEVEE`, `Principled BSDF` socket renames).
   - Use `describe_node_type` / `blender_live_api_lookup(node_type="ShaderNodeMix", property_overrides={"data_type": "RGBA"})` to read exact socket indices/names before linking nodes.
   - Read enum identifiers dynamically when scripting: `[i.identifier for i in bpy.types.RenderSettings.bl_rna.properties["file_format"].enum_items]`.
3. **Materials affect renders via shader nodes, not `diffuse_color`**:
   - Set `bsdf.inputs["Base Color"].default_value = (r, g, b, 1.0)`, `Roughness`, `Metallic`, etc. `mat.diffuse_color` only affects Solid viewport display.
4. **Reliable Geometry & Assembly Hygiene**:
   - Plan dimensions in meters (`1 BU = 1m`) before placing parts; check existing object bounds via `get_object_info` / `blender_live_get_object_info` (`world_bounding_box`).
   - Avoid non-uniform unapplied scales on meshes before bevels/booleans/export — apply transforms (`bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)`).
   - Ensure face normals point outward (`bmesh.ops.recalc_face_normals`) and verify imported/AI-generated models' scale and ground contact (`min_z == 0`) using their world bounding box.
   - When creating multi-part assets, parent sub-parts cleanly to an Empty root or join static meshes with proper material slots so Unity export produces a clean hierarchy.

## 3. Visual Verification Loop (`look` / `blender_live_look`)

Never declare a 3D model finished without visually checking it from multiple angles:

1. **Quick structural check**: `mode="angles"`, `shading="solid"` (or `"wireframe"` / `"xray"` for topology & rigs), `target=["MyAsset"]`, `max_size=768` — produces a fast 2×2 front/right/top/three-quarter contact sheet while keeping context tokens small.
2. **Material & lighting check**: `mode="angles"` or `mode="camera"` with `shading="material"` (fast viewport lookdev) and finally `shading="rendered"` (actual Cycles/EEVEE render).
3. **Asset libraries vs. procedural modeling**:
   - When using direct `mcp-for-blender` with libraries enabled, prefer `search_assets` + `import_asset` (Poly Haven HDRIs/textures/models, Sketchfab, Poly Pizza) for realistic props/environments; only call paid generators (`generate_3d`, `generate_image`, `generate_video`, `generate_gaussian_world`) when explicitly requested by the user.

## 4. Clean Export Handoff to Unity

- **Preferred format: `.glb` (glTF 2.0 binary)** — reliably carries PBR BaseColor/Metallic/Roughness/Normal/Emission textures, vertex colors, skins, shape keys, and animations.
  - Via `Unity-Blender-MCP`: `blender_live_export(filepath="@project/Assets/Models/asset.glb", format="glb", object_names=["AssetRoot"], apply_modifiers=True)`.
  - Via `CoplayDev/unity-mcp`: `blender_bridge(action="import_model", object_names=["AssetRoot"], format="glb", target_size=..., save_prefab=True)`.
- **Rigged / Skinned characters or Shape Keys**: Always pass `apply_modifiers=False` (baking modifiers destroys shape keys and armature deformation). Use `format="fbx"` only when Unity Humanoid Avatar retargeting is explicitly needed.
- **Coordinate system note**: Blender is **Z-up, right-handed**; Unity is **Y-up, left-handed**. Both `export_scene` (glTF/FBX) and `blender_bridge` handle axis conversion automatically — keep front-facing models facing `-Y` in Blender so they face `+Z` (Forward) in Unity.
