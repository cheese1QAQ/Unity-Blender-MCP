"""Frozen-friendly launcher entry point for PyInstaller."""

from unity_blender_mcp.main import cli_main

if __name__ == "__main__":
    raise SystemExit(cli_main())
