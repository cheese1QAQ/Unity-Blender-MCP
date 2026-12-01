# CoplayDev/unity-mcp Tool Groups Reference

Activate any non-core group per session with `manage_tools(action="activate", group="<name>")`.

| Group | Default | Primary Tools | Typical Use Cases |
|---|---|---|---|
| `core` | **Enabled** | `manage_scene`, `manage_gameobject`, `find_gameobjects`, `manage_components`, `manage_prefabs`, `manage_asset`, `manage_material`, `manage_camera`, `manage_editor`, `manage_packages`, `manage_physics`, `manage_build`, `manage_script`, `create_script`, `apply_text_edits`, `delete_script`, `validate_script`, `find_in_file`, `get_sha`, `refresh_unity`, `execute_menu_item`, `execute_code`, `execute_custom_tool`, `read_console`, `batch_execute`, `manage_tools`, `set_active_instance`, `preflight` | Scene/hierarchy CRUD, components, prefabs, materials, C# editing, compilation, batching, screenshots |
| `animation` | Off | `manage_animation` | AnimatorControllers, states/transitions, AnimationClips, 2D sprite animations |
| `ui` | Off | `manage_ui` | UI Toolkit (`UXML`, `USS`, `UIDocument`) authoring & inspection |
| `vfx` | Off | `manage_vfx`, `manage_shader`, `manage_texture`, `manage_sprite`, `manage_graphics` | VFX Graph, custom HLSL/ShaderGraph shaders, procedural textures, URP/HDRP graphics settings |
| `scripting_ext` | Off | `manage_scriptable_object` | Create, inspect, and patch `ScriptableObject` data assets |
| `testing` | Off | `run_tests` | Unity Test Framework EditMode / PlayMode test execution |
| `probuilder` | Off | `manage_probuilder` | In-editor grayboxing & ProBuilder mesh ops (requires `com.unity.probuilder`) |
| `profiling` | Off | `manage_profiler` | Profiler capture, counters, memory snapshots, Frame Debugger |
| `docs` | Off | `unity_reflect`, `unity_docs` | Live C# reflection and Unity API documentation lookup |
| `asset_gen` | Off | `blender_bridge`, `import_model`, `import_model_file`, `generate_model`, `generate_image`, `generate_audio` | Direct Blender socket handoff (`127.0.0.1:9876`), model import pipeline, AI asset generation |
