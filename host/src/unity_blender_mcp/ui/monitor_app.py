"""Dear ImGui 60 FPS desktop monitor — 3D Viewport Pixel Workbench theme."""

from __future__ import annotations

import ctypes
import math
import os
import time
from datetime import datetime
from pathlib import Path

from imgui_bundle import hello_imgui, imgui, immapp

from .. import __version__
from ..config import AppConfig
from ..runtime import HostRuntime
from ..state import StateSnapshot
from .file_dialogs import AsyncDialogPicker

# ==================== 3D Viewport Pixel Workbench Palette ====================
COL_BG_CANVAS = imgui.ImVec4(0.102, 0.110, 0.125, 1.0)      # #1A1C20
COL_CARD_BG = imgui.ImVec4(0.133, 0.145, 0.173, 1.0)        # #22252C
COL_CARD_HOVER = imgui.ImVec4(0.157, 0.173, 0.208, 1.0)     # #282C35
COL_FRAME_BG = imgui.ImVec4(0.082, 0.090, 0.106, 1.0)       # #15171B
COL_BORDER = imgui.ImVec4(0.204, 0.224, 0.271, 1.0)         # #343945
COL_BORDER_HI = imgui.ImVec4(0.310, 0.345, 0.420, 1.0)      # #4F586B
COL_DIVIDER = imgui.ImVec4(0.165, 0.180, 0.216, 1.0)        # #2A2E37

COL_TEXT = imgui.ImVec4(0.920, 0.935, 0.955, 1.0)           # #EBEFF4
COL_MUTED = imgui.ImVec4(0.545, 0.580, 0.650, 1.0)          # #8B94A6

# Signature identity accents
COL_RELAY_MINT = imgui.ImVec4(0.204, 0.827, 0.600, 1.0)     # #34D399
COL_BLENDER_ORANGE = imgui.ImVec4(0.949, 0.549, 0.157, 1.0) # #F28C28
COL_UNITY_CYAN = imgui.ImVec4(0.345, 0.769, 0.863, 1.0)     # #58C4DC
COL_GUIDE_INDIGO = imgui.ImVec4(0.490, 0.560, 0.780, 1.0)   # #7D8FC7

# Pixel LED lamp colors
COL_LED_GREEN = imgui.ImVec4(0.220, 0.880, 0.480, 1.0)      # #38E07A
COL_LED_AMBER = imgui.ImVec4(0.960, 0.745, 0.220, 1.0)      # #F5BE38
COL_LED_RED = imgui.ImVec4(0.940, 0.310, 0.310, 1.0)        # #F04F4F
COL_LED_SLATE = imgui.ImVec4(0.420, 0.455, 0.530, 1.0)      # #6B7487
COL_LED_CYAN = imgui.ImVec4(0.250, 0.850, 0.920, 1.0)       # #40D9EB

# ImGui FreeType builder flags for 100% razor-sharp 1-bit pixel font rasterization
_FT_MONO_HINTING = 1 << 3
_FT_MONOCHROME = 1 << 4


def _u32(col: imgui.ImVec4, alpha_scale: float = 1.0) -> int:
    return imgui.color_convert_float4_to_u32(
        imgui.ImVec4(col.x, col.y, col.z, max(0.0, min(1.0, col.w * alpha_scale)))
    )


def _assets_dir() -> Path:
    return Path(__file__).resolve().parent / "assets"


def _find_pixel_font(preferred: str = "") -> str | None:
    """Locate bundled Fusion Pixel CJK font first, then user path, then OS fallback."""
    assets = _assets_dir()
    candidates: list[str] = []
    if preferred:
        candidates.append(preferred)
    candidates.extend(
        [
            str(assets / "fusion-pixel-12px-monospaced-zh_hans.otf"),
            str(assets / "fusion-pixel-12px-monospaced-zh_hans.ttf"),
        ]
    )
    if os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates.extend([str(win_fonts / "msyh.ttc"), str(win_fonts / "simhei.ttf")])
    else:
        candidates.extend(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            ]
        )
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def _find_cjk_font(preferred: str = "") -> str | None:
    return _find_pixel_font(preferred)


def _apply_windows_window_icon(window_title: str) -> None:
    """Apply custom pixel-art app_icon.ico to Win32 titlebar and taskbar icon."""
    if os.name != "nt":
        return
    ico_path = _assets_dir() / "app_icon.ico"
    if not ico_path.is_file():
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, window_title)
        if not hwnd:
            hwnd = user32.GetActiveWindow()
        if not hwnd:
            return
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        h_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
    except Exception:
        pass


def _fmt_time(ts: float | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def _fmt_uptime(started_at: float) -> str:
    sec = max(0, int(time.time() - started_at))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _status_color(status: str) -> imgui.ImVec4:
    s = status.lower()
    if s in ("running", "connected", "online", "succeeded", "ready"):
        return COL_LED_GREEN
    if s in ("connecting", "compiling", "busy", "queued", "paused", "starting"):
        return COL_LED_AMBER
    if s in ("disabled", "unknown", "local"):
        return COL_LED_SLATE
    return COL_LED_RED


# ==================== Pixel Art Drawing Helpers ====================
def _draw_viewport_grid(dl: imgui.ImDrawList, x0: float, y0: float, w: float, h: float) -> None:
    """Subtle 3D CAD / Blender viewport crosshair grid."""
    step = 44.0
    cross_col = _u32(imgui.ImVec4(0.20, 0.22, 0.26, 0.55))
    dot_col = _u32(imgui.ImVec4(0.24, 0.26, 0.31, 0.40))
    arm = 3.0
    gx = x0 + 22.0
    ix = 0
    while gx < x0 + w:
        gy = y0 + 22.0
        iy = 0
        while gy < y0 + h:
            if (ix + iy) % 2 == 0:
                dl.add_rect_filled(imgui.ImVec2(gx - arm, gy), imgui.ImVec2(gx + arm + 1, gy + 1), cross_col)
                dl.add_rect_filled(imgui.ImVec2(gx, gy - arm), imgui.ImVec2(gx + 1, gy + arm + 1), cross_col)
            else:
                dl.add_rect_filled(imgui.ImVec2(gx, gy), imgui.ImVec2(gx + 1, gy + 1), dot_col)
            gy += step
            iy += 1
        gx += step
        ix += 1


def _draw_pixel_cube_emblem(dl: imgui.ImDrawList, x: float, y: float, size: float = 38.0) -> None:
    """Draw a pixel-art 3D isometric cube emblem matching app_icon.ico."""
    dl.add_rect_filled(imgui.ImVec2(x, y), imgui.ImVec2(x + size, y + size), _u32(COL_FRAME_BG))
    dl.add_rect(imgui.ImVec2(x, y), imgui.ImVec2(x + size, y + size), _u32(COL_BORDER_HI), rounding=0.0, thickness=1.0)
    cx, cy = x + size * 0.5, y + size * 0.5
    r = size * 0.31
    top = imgui.ImVec2(cx, cy - r)
    ur = imgui.ImVec2(cx + r * 0.92, cy - r * 0.45)
    lr = imgui.ImVec2(cx + r * 0.92, cy + r * 0.48)
    bot = imgui.ImVec2(cx, cy + r * 0.95)
    ll = imgui.ImVec2(cx - r * 0.92, cy + r * 0.48)
    ul = imgui.ImVec2(cx - r * 0.92, cy - r * 0.45)
    mid = imgui.ImVec2(cx, cy + r * 0.02)

    dl.add_quad_filled(top, ur, mid, ul, _u32(COL_BLENDER_ORANGE, 0.92))
    dl.add_quad_filled(ul, mid, bot, ll, _u32(COL_UNITY_CYAN, 0.55))
    dl.add_quad_filled(ur, lr, bot, mid, _u32(COL_UNITY_CYAN, 0.85))
    dl.add_line(mid, bot, _u32(COL_RELAY_MINT), 2.0)
    dl.add_rect_filled(imgui.ImVec2(mid.x - 1.5, mid.y - 1.5), imgui.ImVec2(mid.x + 1.5, mid.y + 1.5), _u32(COL_TEXT))


# Compact 5x5 pixel LED dot + 7x7 dark bezel (total ~14-16px — clean, refined, never bulky)
_LED_5X5 = (
    " 111 ",
    "12111",
    "11111",
    "11111",
    " 111 ",
)

_LED_BEZEL_7X7 = (
    "  111  ",
    " 1   1 ",
    "1     1",
    "1     1",
    "1     1",
    " 1   1 ",
    "  111  ",
)


def _draw_compact_pixel_led(
    dl: imgui.ImDrawList,
    cx: float,
    cy: float,
    px: float,
    led_col: imgui.ImVec4,
    pulse: bool = False,
) -> None:
    """Draw a compact, crisp pixel-art LED indicator (~15px) with subtle stepped glow."""
    t = time.perf_counter()
    alpha_mod = 0.68 + 0.32 * math.sin(t * 4.5) if pulse else 1.0

    # Subtle stepped glow ring
    glow_u32 = _u32(led_col, 0.22 * alpha_mod)
    r_g = px * 4.2
    dl.add_rect_filled(imgui.ImVec2(cx - r_g, cy - r_g + px), imgui.ImVec2(cx + r_g, cy + r_g - px), glow_u32)
    dl.add_rect_filled(imgui.ImVec2(cx - r_g + px, cy - r_g), imgui.ImVec2(cx + r_g - px, cy + r_g), glow_u32)

    # 7x7 dark pixel bezel
    bezel_u32 = _u32(imgui.ImVec4(0.05, 0.06, 0.08, 0.95))
    bx0 = math.floor(cx - 3.5 * px)
    by0 = math.floor(cy - 3.5 * px)
    for row_i, row in enumerate(_LED_BEZEL_7X7):
        for col_i, ch in enumerate(row):
            if ch == "1":
                rx, ry = bx0 + col_i * px, by0 + row_i * px
                dl.add_rect_filled(imgui.ImVec2(rx, ry), imgui.ImVec2(rx + px, ry + px), bezel_u32)

    # 5x5 LED pixel core + specular dot
    body_u32 = _u32(led_col, alpha_mod)
    hi_u32 = _u32(
        imgui.ImVec4(
            min(1.0, led_col.x * 0.4 + 0.6),
            min(1.0, led_col.y * 0.4 + 0.6),
            min(1.0, led_col.z * 0.4 + 0.6),
            alpha_mod,
        )
    )
    lx0 = math.floor(cx - 2.5 * px)
    ly0 = math.floor(cy - 2.5 * px)
    for row_i, row in enumerate(_LED_5X5):
        for col_i, ch in enumerate(row):
            if ch == " ":
                continue
            rx, ry = lx0 + col_i * px, ly0 + row_i * px
            dl.add_rect_filled(
                imgui.ImVec2(rx, ry),
                imgui.ImVec2(rx + px, ry + px),
                hi_u32 if ch == "2" else body_u32,
            )


def _draw_pixel_hardware_card(
    dl: imgui.ImDrawList,
    x: float,
    y: float,
    w: float,
    h: float,
    accent: imgui.ImVec4,
    hovered: bool = False,
) -> None:
    """Draw a pixel-styled hardware module card with top accent bar and crisp shadow."""
    bg = _u32(COL_CARD_HOVER if hovered else COL_CARD_BG)
    border = _u32(COL_BORDER_HI if hovered else COL_BORDER)
    acc = _u32(accent, 0.95 if hovered else 0.80)
    shadow = _u32(imgui.ImVec4(0.03, 0.035, 0.045, 0.55))

    dl.add_rect_filled(imgui.ImVec2(x + 3, y + 3), imgui.ImVec2(x + w + 3, y + h + 3), shadow)
    dl.add_rect_filled(imgui.ImVec2(x, y), imgui.ImVec2(x + w, y + h), bg)
    dl.add_rect(imgui.ImVec2(x, y), imgui.ImVec2(x + w, y + h), border, rounding=0.0, thickness=1.0)
    dl.add_rect_filled(imgui.ImVec2(x + 1, y + 1), imgui.ImVec2(x + w - 1, y + 4), acc)
    screw = _u32(COL_BORDER_HI, 0.70)
    dl.add_rect_filled(imgui.ImVec2(x + 6, y + h - 8), imgui.ImVec2(x + 8, y + h - 6), screw)
    dl.add_rect_filled(imgui.ImVec2(x + w - 8, y + h - 8), imgui.ImVec2(x + w - 6, y + h - 6), screw)


def _draw_pixel_slots(
    dl: imgui.ImDrawList,
    x: float,
    y: float,
    active: int,
    total: int,
    fill_col: imgui.ImVec4,
) -> None:
    """Draw compact segmented pixel blocks [■][■][□][□] for Blender concurrency pool."""
    total = max(1, min(total, 8))
    slot_w = 14.0
    slot_h = 8.0
    gap = 4.0
    for i in range(total):
        sx = x + i * (slot_w + gap)
        filled = i < active
        dl.add_rect_filled(
            imgui.ImVec2(sx, y),
            imgui.ImVec2(sx + slot_w, y + slot_h),
            _u32(fill_col if filled else COL_FRAME_BG),
        )
        dl.add_rect(
            imgui.ImVec2(sx, y),
            imgui.ImVec2(sx + slot_w, y + slot_h),
            _u32(fill_col if filled else COL_BORDER_HI),
            rounding=0.0,
            thickness=1.0,
        )


def _apply_workbench_style() -> None:
    style = imgui.get_style()
    style.window_padding = imgui.ImVec2(20.0, 14.0)
    style.frame_padding = imgui.ImVec2(10.0, 6.0)
    style.item_spacing = imgui.ImVec2(10.0, 8.0)
    style.window_rounding = 0.0
    style.child_rounding = 0.0
    style.frame_rounding = 0.0
    style.popup_rounding = 0.0
    style.scrollbar_rounding = 0.0
    style.grab_rounding = 0.0
    style.tab_rounding = 0.0
    style.window_border_size = 0.0
    style.child_border_size = 1.0
    style.frame_border_size = 1.0
    style.popup_border_size = 1.0

    style.set_color_(imgui.Col_.window_bg.value, COL_BG_CANVAS)
    style.set_color_(imgui.Col_.child_bg.value, COL_CARD_BG)
    style.set_color_(imgui.Col_.popup_bg.value, imgui.ImVec4(0.145, 0.158, 0.190, 0.98))
    style.set_color_(imgui.Col_.border.value, COL_BORDER)
    style.set_color_(imgui.Col_.text.value, COL_TEXT)
    style.set_color_(imgui.Col_.text_disabled.value, COL_MUTED)
    style.set_color_(imgui.Col_.frame_bg.value, COL_FRAME_BG)
    style.set_color_(imgui.Col_.frame_bg_hovered.value, imgui.ImVec4(0.14, 0.16, 0.20, 1.0))
    style.set_color_(imgui.Col_.frame_bg_active.value, imgui.ImVec4(0.18, 0.20, 0.25, 1.0))
    style.set_color_(imgui.Col_.button.value, imgui.ImVec4(0.16, 0.18, 0.22, 1.0))
    style.set_color_(imgui.Col_.button_hovered.value, imgui.ImVec4(0.22, 0.25, 0.31, 1.0))
    style.set_color_(imgui.Col_.button_active.value, imgui.ImVec4(0.26, 0.30, 0.38, 1.0))
    style.set_color_(imgui.Col_.header.value, imgui.ImVec4(0.18, 0.21, 0.27, 1.0))
    style.set_color_(imgui.Col_.header_hovered.value, imgui.ImVec4(0.23, 0.27, 0.34, 1.0))
    style.set_color_(imgui.Col_.header_active.value, imgui.ImVec4(0.27, 0.32, 0.40, 1.0))
    style.set_color_(imgui.Col_.separator.value, COL_DIVIDER)
    style.set_color_(imgui.Col_.check_mark.value, COL_RELAY_MINT)
    style.set_color_(imgui.Col_.slider_grab.value, COL_BLENDER_ORANGE)
    style.set_color_(imgui.Col_.slider_grab_active.value, COL_UNITY_CYAN)
    style.set_color_(imgui.Col_.table_header_bg.value, COL_FRAME_BG)
    style.set_color_(imgui.Col_.table_border_strong.value, COL_BORDER)
    style.set_color_(imgui.Col_.table_border_light.value, COL_DIVIDER)
    style.set_color_(imgui.Col_.table_row_bg.value, imgui.ImVec4(0.125, 0.137, 0.165, 1.0))
    style.set_color_(imgui.Col_.table_row_bg_alt.value, imgui.ImVec4(0.145, 0.157, 0.188, 1.0))


class MonitorApp:
    """Stateful Dear ImGui renderer; reads only thread-safe snapshots on the 60 FPS main thread."""

    def __init__(self, runtime: HostRuntime) -> None:
        self.runtime = runtime
        self.active_tab: str = "overview"  # "overview" | "jobs" | "audit" | "settings"
        self.selected_job_id: str = ""
        self.job_autoscroll: bool = True
        self.audit_filter: str = ""
        self.audit_errors_only: bool = False
        self.audit_autoscroll: bool = True
        self.show_token_plain: bool = False

        self.font_small: tuple[imgui.ImFont, float] | None = None
        self.font_body: tuple[imgui.ImFont, float] | None = None
        self.font_title: tuple[imgui.ImFont, float] | None = None

        self._toast_msg: str = ""
        self._toast_until: float = 0.0
        self._style_applied: bool = False

        self._draft: AppConfig = runtime.config_manager.get()
        self._new_root_alias: str = ""
        self._new_root_path: str = ""
        self._draft_dirty: bool = False
        self._picker = AsyncDialogPicker()

    @staticmethod
    def _derive_workspace_alias(folder_path: str, existing: dict[str, str]) -> str:
        import re

        base = Path(folder_path).name or "workspace"
        clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("_") or "workspace"
        if clean not in existing:
            return clean
        for i in range(2, 99):
            cand = f"{clean}_{i}"
            if cand not in existing:
                return cand
        return f"{clean}_{int(time.time()) % 1000}"

    def _poll_picker_results(self) -> None:
        for key, chosen in self._picker.drain():
            if key == "overview_add_workspace":
                self._reload_draft()
                alias = self._derive_workspace_alias(chosen, self._draft.security.allowed_roots)
                self._draft.security.allowed_roots[alias] = chosen
                self._save_draft(f"已添加工作区 @{alias} 并保存生效")
            elif key == "settings_new_workspace":
                self._new_root_path = chosen
                if not self._new_root_alias.strip():
                    self._new_root_alias = self._derive_workspace_alias(
                        chosen, self._draft.security.allowed_roots
                    )
                self._draft_dirty = True
            elif key.startswith("settings_root:"):
                alias = key.split(":", 1)[1]
                self._draft.security.allowed_roots[alias] = chosen
                self._save_draft(f"已更新工作区 @{alias}")
            elif key == "blender_exe":
                self._draft.compute.blender_exe = chosen
                self._draft_dirty = True
            elif key == "python_exe":
                self._draft.compute.python_exe = chosen
                self._draft_dirty = True
            elif key == "editor_log":
                self._draft.unity.editor_log_path = chosen
                self._draft_dirty = True
            elif key == "cloudflared_exe":
                self._draft.tunnel.cloudflare.executable = chosen
                self._draft_dirty = True

    def _toast(self, msg: str, duration: float = 3.0) -> None:
        self._toast_msg = msg
        self._toast_until = time.time() + duration

    def _reload_draft(self) -> None:
        self._draft = self.runtime.config_manager.get()
        self._draft_dirty = False

    def _save_draft(self, toast_msg: str = "配置已保存并生效") -> bool:
        # Auto-commit pending workspace folder input if user typed it and clicked Save directly
        pending_path = self._new_root_path.strip()
        if pending_path:
            pending_alias = self._new_root_alias.strip().lstrip("@") or self._derive_workspace_alias(
                pending_path, self._draft.security.allowed_roots
            )
            self._draft.security.allowed_roots[pending_alias] = pending_path
            self._new_root_alias = ""
            self._new_root_path = ""
        try:
            self.runtime.config_manager.replace(self._draft, persist=True)
            self._draft_dirty = False
            self._toast(toast_msg)
            return True
        except Exception as exc:
            self._toast(f"保存失败: {exc}", duration=5.0)
            return False

    def _push_font(self, font_spec: tuple[imgui.ImFont, float] | None) -> bool:
        if font_spec is not None:
            imgui.push_font(font_spec[0], font_spec[1])
            return True
        return False

    # -------------------- Main Frame Entry --------------------
    def render_frame(self) -> None:
        if not self._style_applied:
            _apply_workbench_style()
            self._style_applied = True

        self._poll_picker_results()
        snap = self.runtime.state.snapshot()
        dl = imgui.get_window_draw_list()
        win_pos = imgui.get_window_pos()
        win_size = imgui.get_window_size()

        _draw_viewport_grid(dl, win_pos.x, win_pos.y, win_size.x, win_size.y)
        self._render_top_header(snap)

        avail = imgui.get_content_region_avail()
        body_h = max(240.0, avail.y - 46.0)

        imgui.push_style_color(imgui.Col_.child_bg.value, imgui.ImVec4(0.0, 0.0, 0.0, 0.0))
        if imgui.begin_child("MainCanvas", imgui.ImVec2(0.0, body_h), 0):
            if self.active_tab == "overview":
                self._render_overview_tab(snap)
            elif self.active_tab == "jobs":
                self._render_jobs_tab(snap)
            elif self.active_tab == "audit":
                self._render_audit_tab(snap)
            elif self.active_tab == "settings":
                self._render_settings_tab()
        imgui.end_child()
        imgui.pop_style_color(1)

        self._render_footer(snap)
        self._render_updater_popup(snap)

    # -------------------- Top Header & Pixel Nav --------------------
    def _render_top_header(self, snap: StateSnapshot) -> None:
        dl = imgui.get_window_draw_list()
        start = imgui.get_cursor_screen_pos()

        _draw_pixel_cube_emblem(dl, start.x, start.y + 2.0, 38.0)

        imgui.set_cursor_screen_pos(imgui.ImVec2(start.x + 50.0, start.y + 1.0))
        pushed = self._push_font(self.font_title)
        imgui.text_colored(COL_TEXT, "unity-blender-mcp")
        if pushed:
            imgui.pop_font()

        imgui.set_cursor_screen_pos(imgui.ImVec2(start.x + 51.0, start.y + 27.0))
        pushed_s = self._push_font(self.font_small)
        imgui.text_colored(COL_MUTED, f"3D WORKBENCH HOST v{__version__}")

        # Show clickable pixel badge right next to version when a newer GitHub Release is available
        up = snap.updater
        if up.status in ("available", "downloading", "verifying", "extracting", "restarting"):
            imgui.same_line(0.0, 10.0)
            if up.status == "available":
                badge_txt = f"↑ 新版 {up.latest_version}"
            elif up.status == "downloading":
                badge_txt = f"下载中 {int(up.progress * 100)}%"
            elif up.status == "restarting":
                badge_txt = "正在重启更新..."
            else:
                badge_txt = "正在处理更新..."
            imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.12, 0.30, 0.22, 1.0))
            imgui.push_style_color(imgui.Col_.border.value, COL_RELAY_MINT)
            if imgui.small_button(f"{badge_txt}##hdr_upd"):
                imgui.open_popup("##popup_updater")
            imgui.pop_style_color(2)
        if pushed_s:
            imgui.pop_font()

        active_jobs = sum(1 for j in snap.jobs if j.status in ("queued", "running"))
        err_count = sum(1 for a in snap.audit_logs if not a.ok)
        tabs = [
            ("overview", "总览 OVERVIEW"),
            ("jobs", f"任务 JOBS ({active_jobs})" if active_jobs else "任务 JOBS"),
            ("audit", f"审计 AUDIT ({err_count}!)" if err_count else "审计 AUDIT"),
            ("settings", "设置 SETTINGS *" if self._draft_dirty else "设置 SETTINGS"),
        ]

        win_w = imgui.get_window_width()
        tab_widths = [imgui.calc_text_size(lbl).x + 24.0 for _, lbl in tabs]
        total_tabs_w = sum(tab_widths) + 8.0 * (len(tabs) - 1)
        nav_x = max(start.x + 340.0, imgui.get_window_pos().x + win_w - 20.0 - total_tabs_w)

        cur_x = nav_x
        for (tid, lbl), tw in zip(tabs, tab_widths):
            imgui.set_cursor_screen_pos(imgui.ImVec2(cur_x, start.y + 7.0))
            is_active = self.active_tab == tid
            if is_active:
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.19, 0.22, 0.28, 1.0))
                imgui.push_style_color(imgui.Col_.border.value, COL_UNITY_CYAN)
            else:
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.12, 0.13, 0.16, 0.85))
                imgui.push_style_color(imgui.Col_.border.value, COL_BORDER)
            if imgui.button(f"{lbl}##nav_{tid}", imgui.ImVec2(tw, 28.0)):
                self.active_tab = tid
            imgui.pop_style_color(2)
            cur_x += tw + 8.0

        imgui.set_cursor_screen_pos(imgui.ImVec2(start.x, start.y + 48.0))
        imgui.separator()
        imgui.dummy(imgui.ImVec2(0.0, 2.0))

    # -------------------- Tab 1: Minimal Pixel-Lamp Overview --------------------
    def _render_overview_tab(self, snap: StateSnapshot) -> None:
        avail = imgui.get_content_region_avail()
        dl = imgui.get_window_draw_list()

        gap = 20.0
        card_w = min(340.0, max(250.0, (avail.x - gap * 2.0 - 40.0) / 3.0))
        card_h = 200.0
        guide_h = 122.0
        row_w = card_w * 3.0 + gap * 2.0

        block_h = 54.0 + card_h + 18.0 + guide_h + 22.0 + 34.0
        top_pad = max(14.0, (avail.y - block_h) * 0.42)
        left_pad = max(12.0, (avail.x - row_w) * 0.5)

        origin = imgui.get_cursor_screen_pos()

        # Centered Pixel Title
        title_txt = "节点状态监视器"
        pushed_t = self._push_font(self.font_title)
        title_w = imgui.calc_text_size(title_txt).x
        imgui.set_cursor_screen_pos(imgui.ImVec2(origin.x + (avail.x - title_w) * 0.5, origin.y + top_pad))
        imgui.text_colored(COL_TEXT, title_txt)
        if pushed_t:
            imgui.pop_font()

        sub_txt = "REMOTE RELAY  ·  BLENDER CLI  ·  UNITY EDITOR"
        pushed_s = self._push_font(self.font_small)
        sub_w = imgui.calc_text_size(sub_txt).x
        imgui.set_cursor_screen_pos(imgui.ImVec2(origin.x + (avail.x - sub_w) * 0.5, origin.y + top_pad + 30.0))
        imgui.text_colored(COL_MUTED, sub_txt)
        if pushed_s:
            imgui.pop_font()

        cards_y = origin.y + top_pad + 56.0
        x0 = origin.x + left_pad

        # --- Card 1: Remote Relay / Tunnel Status Lamp ---
        t = snap.tunnel
        if t.mode == "local":
            r_col, r_pulse, r_word = COL_LED_SLATE, False, "LOCAL"
            r_line1 = "仅本地监听 127.0.0.1"
            r_line2 = f"活跃请求 {t.active_sessions} · 累计 {t.total_requests}"
            r_btn = "复制"
        elif t.state == "connected":
            r_col, r_pulse, r_word = COL_LED_GREEN, False, "ONLINE"
            rtt_part = f"{t.rtt_ms:.0f} ms" if t.rtt_ms is not None else "已就绪"
            mode_name = "Relay" if t.mode == "relay" else "Cloudflare"
            r_line1 = f"{mode_name} 已连通 · {rtt_part}"
            r_line2 = f"活跃请求 {t.active_sessions} · 累计 {t.total_requests}"
            r_btn = "重连"
        elif t.state == "connecting":
            r_col, r_pulse, r_word = COL_LED_AMBER, True, "LINKING"
            r_line1 = f"正在连接远端 ({t.mode})..."
            r_line2 = f"重试次数 {t.reconnect_count}"
            r_btn = "重连"
        else:
            r_col, r_pulse, r_word = COL_LED_RED, False, "OFFLINE"
            r_line1 = f"远端未连通 ({t.mode})"
            r_line2 = (t.last_error[:28] + "...") if len(t.last_error) > 28 else (t.last_error or "点右下角 [配置] 填写隧道")
            r_btn = "重连"

        r_act, r_cfg = self._draw_status_lamp_card(
            dl,
            card_id="remote",
            x=x0,
            y=cards_y,
            w=card_w,
            h=card_h,
            tag="01 / REMOTE",
            title="远端服务器",
            accent=COL_RELAY_MINT,
            led_col=r_col,
            pulse=r_pulse,
            status_word=r_word,
            line1=r_line1,
            line2=r_line2,
            action_label=r_btn,
        )
        if r_act:
            if t.mode == "local":
                url = self.runtime.get_effective_mcp_url()
                imgui.set_clipboard_text(url)
                self._toast(f"已复制 MCP 地址: {url}")
            else:
                self.runtime.trigger_restart_tunnel()
                self._toast("已触发远端隧道重连")
        if r_cfg:
            self._reload_draft()
            imgui.open_popup("##popup_cfg_remote")

        # --- Card 2: Blender CLI + Live MCP Status Lamp ---
        b = snap.blender
        missing_blender = bool(b.blender_version) and b.blender_version.startswith(("not", "error"))
        live_tag = ""
        if b.live_enabled:
            if b.live_status == "online":
                live_tag = f"Live: ONLINE ({b.live_scene or '9876'})"
            else:
                live_tag = "Live: OFFLINE"

        if missing_blender and not (b.live_enabled and b.live_status == "online"):
            b_col, b_pulse, b_word = COL_LED_RED, False, "MISSING"
            b_line1 = "未找到 blender.exe"
            b_line2 = live_tag or "点右下角 [配置] 浏览选择路径"
        elif b.running_count >= b.max_concurrency:
            b_col, b_pulse, b_word = COL_LED_AMBER, True, "FULL"
            b_line1 = f"满载运行 {b.running_count} / {b.max_concurrency}"
            b_line2 = live_tag or (b.active_scripts[0] if b.active_scripts else "等待并发槽位释放")
        elif b.running_count > 0:
            b_col, b_pulse, b_word = COL_LED_CYAN, True, "RUNNING"
            b_line1 = f"无头建模中 {b.running_count} / {b.max_concurrency}"
            b_line2 = live_tag or (b.active_scripts[0] if b.active_scripts else "Blender CLI 执行中")
        elif b.live_enabled and b.live_status != "online":
            b_col, b_pulse, b_word = COL_LED_AMBER, False, "CLI OK"
            b_line1 = (b.blender_version or "无头就绪")[:28]
            b_line2 = "Live Blender MCP 未连通"
        else:
            b_col, b_pulse, b_word = COL_LED_GREEN, False, "READY"
            ver_short = b.blender_version if b.blender_version else "待检测版本"
            b_line1 = ver_short[:28]
            b_line2 = live_tag if live_tag else f"算力池待命 · 0 / {b.max_concurrency} 槽位"

        b_act, b_cfg = self._draw_status_lamp_card(
            dl,
            card_id="blender",
            x=x0 + card_w + gap,
            y=cards_y,
            w=card_w,
            h=card_h,
            tag="02 / BLENDER",
            title="Blender 引擎",
            accent=COL_BLENDER_ORANGE,
            led_col=b_col,
            pulse=b_pulse,
            status_word=b_word,
            line1=b_line1,
            line2=b_line2,
            action_label="检测",
            slots=(b.running_count, b.max_concurrency),
        )
        if b_act:
            self.runtime.trigger_detect_blender()
            self._toast("正在检测 Blender 版本...")
        if b_cfg:
            self._reload_draft()
            imgui.open_popup("##popup_cfg_blender")

        # --- Card 3: Unity Editor Status Lamp ---
        u = snap.unity
        if u.status == "online" and not u.lock_holder:
            u_col, u_pulse, u_word = COL_LED_GREEN, False, "ONLINE"
            dirty_tag = " [DIRTY]" if u.is_dirty is True else (" [CLEAN]" if u.is_dirty is False else "")
            u_line1 = f"场景: {u.active_scene or '已连接'}{dirty_tag}"
            u_line2 = "全局互斥锁空闲"
        elif u.status in ("compiling", "busy") or u.lock_holder:
            u_col, u_pulse, u_word = COL_LED_AMBER, True, "BUSY" if u.lock_holder else "RELOAD"
            u_line1 = f"执行中: {u.lock_holder[:22]}" if u.lock_holder else "Unity 编译 / 重载中..."
            u_line2 = f"互斥队列等待: {len(u.lock_queue)}"
        elif u.status == "unknown":
            u_col, u_pulse, u_word = COL_LED_SLATE, False, "STANDBY"
            u_line1 = "尚未探测 Unity MCP"
            u_line2 = "点击右下角 [探测] 或 [配置]"
        else:
            u_col, u_pulse, u_word = COL_LED_RED, False, "OFFLINE"
            u_line1 = "未连接到本地 Unity MCP"
            u_line2 = u.mcp_url or "127.0.0.1:8081/mcp"

        u_act, u_cfg = self._draw_status_lamp_card(
            dl,
            card_id="unity",
            x=x0 + (card_w + gap) * 2.0,
            y=cards_y,
            w=card_w,
            h=card_h,
            tag="03 / UNITY",
            title="Unity 编辑器",
            accent=COL_UNITY_CYAN,
            led_col=u_col,
            pulse=u_pulse,
            status_word=u_word,
            line1=u_line1,
            line2=u_line2,
            action_label="探测",
        )
        if u_act:
            self.runtime.trigger_probe_unity()
            self._toast("正在探测本地 Unity MCP...")
        if u_cfg:
            self._reload_draft()
            imgui.open_popup("##popup_cfg_unity")

        # Render inline card configuration popups
        self._render_card_config_popups()

        # --- Card 4: Concise Quick-Start Guide Card ---
        guide_y = cards_y + card_h + 18.0
        self._draw_quick_guide_card(dl, x0, guide_y, row_w, guide_h)

        # --- Compact Quick Control Strip ---
        ctrl_y = guide_y + guide_h + 20.0
        btn_h = 32.0
        btn_gap = 12.0
        pause_lbl = "恢复接收 (RESUME)" if snap.paused else "暂停接收 (PAUSE)"
        ro_lbl = "关闭只读 (RO ON)" if snap.read_only else "只读模式 (READ-ONLY)"
        kill_lbl = "急停全部任务 (KILL)"
        copy_lbl = "复制 MCP 地址"

        btn_specs = [
            ("pause", pause_lbl, 168.0),
            ("ro", ro_lbl, 180.0),
            ("kill", kill_lbl, 170.0),
            ("copy", copy_lbl, 150.0),
        ]
        total_ctrl_w = sum(w for _, _, w in btn_specs) + btn_gap * (len(btn_specs) - 1)
        bx = origin.x + max(12.0, (avail.x - total_ctrl_w) * 0.5)

        for bid, blbl, bw in btn_specs:
            imgui.set_cursor_screen_pos(imgui.ImVec2(bx, ctrl_y))
            pushed_cols = 0
            if bid == "pause" and snap.paused:
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.55, 0.42, 0.10, 1.0))
                imgui.push_style_color(imgui.Col_.border.value, COL_LED_AMBER)
                pushed_cols = 2
            elif bid == "ro" and snap.read_only:
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.58, 0.30, 0.08, 1.0))
                imgui.push_style_color(imgui.Col_.border.value, COL_BLENDER_ORANGE)
                pushed_cols = 2
            elif bid == "kill":
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.32, 0.13, 0.14, 1.0))
                imgui.push_style_color(imgui.Col_.button_hovered.value, imgui.ImVec4(0.52, 0.16, 0.18, 1.0))
                imgui.push_style_color(imgui.Col_.border.value, COL_LED_RED)
                pushed_cols = 3

            if imgui.button(f"{blbl}##ctrl_{bid}", imgui.ImVec2(bw, btn_h)):
                if bid == "pause":
                    paused = self.runtime.toggle_pause()
                    self._toast("已暂停接收外部请求" if paused else "已恢复接收外部请求")
                elif bid == "ro":
                    ro = self.runtime.toggle_read_only()
                    self._toast("已开启只读模式" if ro else "已关闭只读模式")
                elif bid == "kill":
                    self.runtime.trigger_kill_all()
                    self._toast("已发送急停全部任务指令")
                elif bid == "copy":
                    url = self.runtime.get_effective_mcp_url()
                    imgui.set_clipboard_text(url)
                    self._toast(f"已复制: {url}")

            if pushed_cols:
                imgui.pop_style_color(pushed_cols)
            bx += bw + btn_gap

    def _draw_status_lamp_card(
        self,
        dl: imgui.ImDrawList,
        *,
        card_id: str,
        x: float,
        y: float,
        w: float,
        h: float,
        tag: str,
        title: str,
        accent: imgui.ImVec4,
        led_col: imgui.ImVec4,
        pulse: bool,
        status_word: str,
        line1: str,
        line2: str,
        action_label: str,
        slots: tuple[int, int] | None = None,
    ) -> tuple[bool, bool]:
        """Render a compact pixel-lamp card; returns (action_clicked, config_clicked)."""
        mouse = imgui.get_mouse_pos()
        hovered = (x <= mouse.x <= x + w) and (y <= mouse.y <= y + h)
        _draw_pixel_hardware_card(dl, x, y, w, h, accent, hovered=hovered)

        # Top tag + card title
        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, y + 14.0))
        ps = self._push_font(self.font_small)
        imgui.text_colored(accent, tag)
        if ps:
            imgui.pop_font()

        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, y + 32.0))
        imgui.text_colored(COL_TEXT, title)

        # Compact inline pixel LED (~15px) + status word on one clean line
        led_cx = x + 28.0
        led_cy = y + 76.0
        _draw_compact_pixel_led(dl, led_cx, led_cy, px=2.0, led_col=led_col, pulse=pulse)

        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 48.0, y + 63.0))
        pt = self._push_font(self.font_title)
        imgui.text_colored(led_col, status_word)
        if pt:
            imgui.pop_font()

        # Optional Blender concurrency pixel slot bar
        info_y = y + 106.0
        if slots is not None:
            _draw_pixel_slots(dl, x + 16.0, y + 102.0, slots[0], slots[1], accent)
            info_y = y + 118.0

        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, info_y))
        imgui.text_colored(COL_TEXT, line1)

        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, info_y + 20.0))
        ps2 = self._push_font(self.font_small)
        imgui.text_colored(COL_MUTED, line2)
        if ps2:
            imgui.pop_font()

        # Bottom-right: quick action + [配置] button
        btn_h = 24.0
        cfg_w = 56.0
        act_w = 56.0
        btn_y = y + h - btn_h - 12.0
        cfg_x = x + w - cfg_w - 12.0
        act_x = cfg_x - act_w - 6.0

        ps3 = self._push_font(self.font_small)
        imgui.set_cursor_screen_pos(imgui.ImVec2(act_x, btn_y))
        act_clicked = imgui.button(f"{action_label}##act_{card_id}", imgui.ImVec2(act_w, btn_h))

        imgui.set_cursor_screen_pos(imgui.ImVec2(cfg_x, btn_y))
        imgui.push_style_color(imgui.Col_.border.value, accent)
        cfg_clicked = imgui.button(f"配置##cfg_{card_id}", imgui.ImVec2(cfg_w, btn_h))
        imgui.pop_style_color(1)
        if ps3:
            imgui.pop_font()

        return act_clicked, cfg_clicked

    def _draw_quick_guide_card(
        self, dl: imgui.ImDrawList, x: float, y: float, w: float, h: float
    ) -> None:
        """Concise 3-step usage guide card with one-click Workspace Folder browser."""
        cur_roots = self.runtime.config_manager.get().security.allowed_roots
        accent = COL_LED_AMBER if not cur_roots else COL_GUIDE_INDIGO
        _draw_pixel_hardware_card(dl, x, y, w, h, accent, hovered=False)

        imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, y + 12.0))
        ps = self._push_font(self.font_small)
        if not cur_roots:
            imgui.text_colored(COL_LED_AMBER, "04 / QUICK START · ⚠ 尚未设置工作区目录（AI 暂无法读写文件/截图）")
        else:
            names = ", ".join(f"@{k}" for k in list(cur_roots.keys())[:4])
            imgui.text_colored(COL_GUIDE_INDIGO, f"04 / QUICK START · 已挂载工作区 ({len(cur_roots)}): {names}")
        if ps:
            imgui.pop_font()

        # One-click browse button in top-right of guide card
        ps_btn = self._push_font(self.font_small)
        btn_w = 138.0
        imgui.set_cursor_screen_pos(imgui.ImVec2(x + w - btn_w - 14.0, y + 8.0))
        imgui.push_style_color(imgui.Col_.border.value, COL_LED_AMBER if not cur_roots else COL_RELAY_MINT)
        if imgui.button("+ 浏览添加工作区##ov_add_ws", imgui.ImVec2(btn_w, 22.0)):
            self._picker.pick_folder("overview_add_workspace", "选择 AI 可读写的工作区目录（如 Unity 工程根目录）")
        imgui.pop_style_color(1)
        if ps_btn:
            imgui.pop_font()

        steps = [
            ("1. 设工作区", "点右上角 [+ 浏览添加工作区] 选定项目文件夹，再点上方各卡片右下角 [配置] 浏览选定路径。"),
            ("2. 看状态灯", "远端服务器绿灯 (或本地 LOCAL)、Blender 绿灯 READY、Unity 打开工程并运行插件亮绿灯 ONLINE。"),
            ("3. 连 Agent", "点下方 [复制 MCP 地址] 与右下角 [复制 Token]，填入 AI 客户端 Header (Authorization: Bearer <Token>)。"),
        ]
        row_y = y + 36.0
        for badge, desc in steps:
            imgui.set_cursor_screen_pos(imgui.ImVec2(x + 16.0, row_y))
            imgui.text_colored(COL_RELAY_MINT, badge)
            imgui.set_cursor_screen_pos(imgui.ImVec2(x + 108.0, row_y))
            imgui.text_colored(COL_TEXT, desc)
            row_y += 26.0

    # -------------------- Per-Card Quick Config Popups --------------------
    def _render_card_config_popups(self) -> None:
        # 1. Remote Tunnel Popup
        imgui.set_next_window_size(imgui.ImVec2(500.0, 0.0), imgui.Cond_.appearing.value)
        if imgui.begin_popup("##popup_cfg_remote"):
            imgui.text_colored(COL_RELAY_MINT, "01 / 远端服务器穿透配置")
            imgui.separator()
            modes = ["local", "relay", "cloudflare"]
            cur_idx = modes.index(self._draft.tunnel.mode) if self._draft.tunnel.mode in modes else 0
            imgui.set_next_item_width(220)
            ch, new_idx = imgui.combo("穿透模式##pop", cur_idx, modes)
            if ch:
                self._draft.tunnel.mode = modes[new_idx]  # type: ignore[assignment]

            if self._draft.tunnel.mode == "relay":
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.relay.ws_url = imgui.input_text("Relay WSS", self._draft.tunnel.relay.ws_url)
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.relay.public_url = imgui.input_text("公网 MCP URL", self._draft.tunnel.relay.public_url)
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.relay.host_token = imgui.input_text(
                    "Host Token", self._draft.tunnel.relay.host_token, imgui.InputTextFlags_.password.value
                )
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.relay.host_id = imgui.input_text("Host ID", self._draft.tunnel.relay.host_id)
                imgui.set_next_item_width(-120)
                _, self._draft.server.bearer_token = imgui.input_text(
                    "Bearer Token", self._draft.server.bearer_token, imgui.InputTextFlags_.password.value
                )
            elif self._draft.tunnel.mode == "cloudflare":
                imgui.set_next_item_width(-180)
                _, self._draft.tunnel.cloudflare.executable = imgui.input_text("cloudflared", self._draft.tunnel.cloudflare.executable)
                imgui.same_line()
                if imgui.button("浏览##pop_cf"):
                    self._picker.pick_file("cloudflared_exe", "选择 cloudflared.exe", "Executable (*.exe)|*.exe|All files (*.*)|*.*")
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.cloudflare.token = imgui.input_text(
                    "Tunnel Token", self._draft.tunnel.cloudflare.token, imgui.InputTextFlags_.password.value
                )
                imgui.set_next_item_width(-120)
                _, self._draft.tunnel.cloudflare.public_url = imgui.input_text("固定 URL(可选)", self._draft.tunnel.cloudflare.public_url)
            else:
                imgui.text_colored(COL_MUTED, "仅监听本机 127.0.0.1，不暴露公网。")

            imgui.separator()
            imgui.push_style_color(imgui.Col_.border.value, COL_RELAY_MINT)
            if imgui.button("保存并重连##pop_remote"):
                if self._save_draft("远端穿透配置已保存，正在重连..."):
                    self.runtime.trigger_restart_tunnel()
                    imgui.close_current_popup()
            imgui.pop_style_color(1)
            imgui.same_line()
            if imgui.button("取消##pop_remote"):
                imgui.close_current_popup()
            imgui.end_popup()

        # 2. Blender CLI + Live MCP Popup
        imgui.set_next_window_size(imgui.ImVec2(530.0, 0.0), imgui.Cond_.appearing.value)
        if imgui.begin_popup("##popup_cfg_blender"):
            imgui.text_colored(COL_BLENDER_ORANGE, "02 / Blender 无头 CLI 与 Live MCP 配置")
            imgui.separator()
            imgui.set_next_item_width(-175)
            _, self._draft.compute.blender_exe = imgui.input_text(
                "blender.exe", self._draft.compute.blender_exe
            )
            imgui.same_line()
            if imgui.button("浏览##pop_bld"):
                self._picker.pick_file("blender_exe", "选择 blender.exe", "Blender (blender.exe)|blender.exe|Executable (*.exe)|*.exe|All files (*.*)|*.*")
            imgui.set_next_item_width(-175)
            _, self._draft.compute.blender_max_concurrency = imgui.slider_int(
                "最大并发数", self._draft.compute.blender_max_concurrency, 1, 8
            )
            imgui.separator()
            _, self._draft.blender_live.enabled = imgui.checkbox(
                "启用实时 Blender MCP（支持 mcp-for-blender v2.1 TCP:9876 或 HTTP MCP）",
                self._draft.blender_live.enabled,
            )
            if self._draft.blender_live.enabled:
                imgui.set_next_item_width(-175)
                _, self._draft.blender_live.mcp_url = imgui.input_text(
                    "Live 地址", self._draft.blender_live.mcp_url
                )
            imgui.separator()
            imgui.push_style_color(imgui.Col_.border.value, COL_BLENDER_ORANGE)
            if imgui.button("保存并检测##pop_blender"):
                if self._save_draft("Blender 配置已保存，正在检测 CLI 与 Live 状态..."):
                    self.runtime.trigger_detect_blender()
                    imgui.close_current_popup()
            imgui.pop_style_color(1)
            imgui.same_line()
            if imgui.button("取消##pop_blender"):
                imgui.close_current_popup()
            imgui.end_popup()

        # 3. Unity Bridge Popup
        imgui.set_next_window_size(imgui.ImVec2(520.0, 0.0), imgui.Cond_.appearing.value)
        if imgui.begin_popup("##popup_cfg_unity"):
            imgui.text_colored(COL_UNITY_CYAN, "03 / Unity 编辑器配置")
            imgui.separator()
            imgui.set_next_item_width(-175)
            _, self._draft.unity.mcp_url = imgui.input_text("Unity MCP URL", self._draft.unity.mcp_url)
            imgui.set_next_item_width(-175)
            _, self._draft.unity.editor_log_path = imgui.input_text("Editor.log", self._draft.unity.editor_log_path)
            imgui.same_line()
            if imgui.button("浏览##pop_ulog"):
                self._picker.pick_file("editor_log", "选择 Unity Editor.log", "Log files (*.log)|*.log|All files (*.*)|*.*")
            imgui.separator()
            imgui.push_style_color(imgui.Col_.border.value, COL_UNITY_CYAN)
            if imgui.button("保存并探测##pop_unity"):
                if self._save_draft("Unity 配置已保存，正在探测连通性..."):
                    self.runtime.trigger_probe_unity()
                    imgui.close_current_popup()
            imgui.pop_style_color(1)
            imgui.same_line()
            if imgui.button("打开 Editor.log##pop_unity"):
                ok = self.runtime.open_editor_log()
                self._toast("已打开 Editor.log" if ok else "未找到 Editor.log")
            imgui.same_line()
            if imgui.button("取消##pop_unity"):
                imgui.close_current_popup()
            imgui.end_popup()

    # -------------------- Bottom Instrument Footer --------------------
    def _render_footer(self, snap: StateSnapshot) -> None:
        imgui.separator()
        imgui.dummy(imgui.ImVec2(0.0, 2.0))

        ps = self._push_font(self.font_small)
        eff_url = self.runtime.get_effective_mcp_url()
        imgui.text_colored(COL_MUTED, f"MCP: {eff_url}")
        imgui.same_line()
        imgui.text_colored(COL_MUTED, f"  |  UPTIME {_fmt_uptime(snap.started_at)}")

        if snap.paused:
            imgui.same_line()
            imgui.text_colored(COL_LED_AMBER, "  [PAUSED]")
        if snap.read_only:
            imgui.same_line()
            imgui.text_colored(COL_BLENDER_ORANGE, "  [READ-ONLY]")

        if self._toast_msg and time.time() < self._toast_until:
            imgui.same_line()
            imgui.text_colored(COL_RELAY_MINT, f"   >> {self._toast_msg}")

        right_w = 282.0
        win_w = imgui.get_window_width()
        imgui.same_line(max(420.0, win_w - right_w - 20.0))
        if imgui.small_button("检查更新"):
            self.runtime.trigger_check_update()
            imgui.open_popup("##popup_updater")
        imgui.same_line()
        if imgui.small_button("复制 Token"):
            tok = self.runtime.config_manager.get().server.bearer_token
            imgui.set_clipboard_text(tok)
            self._toast("已复制 Bearer Token")
        imgui.same_line()
        if imgui.small_button("轮换 Token"):
            tok = self.runtime.rotate_bearer_token()
            imgui.set_clipboard_text(tok)
            self._reload_draft()
            self._toast("已轮换并复制新 Token")
        if ps:
            imgui.pop_font()

    def _render_updater_popup(self, snap: StateSnapshot) -> None:
        up = snap.updater
        imgui.set_next_window_size(imgui.ImVec2(520.0, 0.0), imgui.Cond_.appearing.value)
        if imgui.begin_popup("##popup_updater"):
            imgui.text_colored(COL_RELAY_MINT, "软件在线更新 // GitHub Releases")
            imgui.separator()
            imgui.text(f"当前版本: v{up.current_version or __version__}")
            if up.latest_version:
                imgui.same_line(0.0, 20.0)
                imgui.text_colored(
                    COL_LED_GREEN if up.status == "available" else COL_MUTED,
                    f"最新版本: {up.latest_version}",
                )

            status_map = {
                "idle": "点击下方按钮检查 GitHub 最新版本。",
                "checking": "正在连接 GitHub Releases 检查更新...",
                "up_to_date": "当前已是最新版本！",
                "available": "发现新版本，支持一键下载校验并自动替换重启（保留 config.toml 与日志）。",
                "downloading": f"正在下载更新包... {up.downloaded_mb:.1f} / {up.total_mb:.1f} MB ({int(up.progress * 100)}%)",
                "verifying": "正在校验 SHA256SUMS.txt 完整性...",
                "extracting": "正在解压更新包...",
                "restarting": "更新已就绪，正在退出并启动新版本...",
                "ready_manual": "更新包已下载校验完成。",
                "error": "更新检查或下载出现异常。",
            }
            imgui.text_colored(
                COL_LED_RED if up.status == "error" else (COL_LED_AMBER if up.status in ("downloading", "verifying", "extracting", "checking") else COL_TEXT),
                status_map.get(up.status, up.status),
            )

            if up.status in ("downloading", "verifying", "extracting", "restarting"):
                imgui.progress_bar(up.progress, imgui.ImVec2(-1.0, 18.0), f"{int(up.progress * 100)}%")

            if up.error:
                imgui.text_wrapped(up.error)

            if up.release_notes:
                imgui.separator()
                imgui.text_colored(COL_MUTED, "更新说明:")
                if imgui.begin_child("##upd_notes", imgui.ImVec2(0.0, 110.0), imgui.ChildFlags_.borders.value):
                    ps = self._push_font(self.font_small)
                    imgui.text_wrapped(up.release_notes)
                    if ps:
                        imgui.pop_font()
                imgui.end_child()

            imgui.separator()
            busy = up.status in ("checking", "downloading", "verifying", "extracting", "restarting")
            if up.status == "available" and up.has_asset and not busy:
                imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.14, 0.34, 0.25, 1.0))
                imgui.push_style_color(imgui.Col_.border.value, COL_RELAY_MINT)
                btn_txt = "立即下载并更新重启" if up.can_self_update else "下载并校验更新包"
                if imgui.button(btn_txt):
                    self.runtime.trigger_download_and_install()
                imgui.pop_style_color(2)
                imgui.same_line()

            if not busy:
                if imgui.button("重新检查"):
                    self.runtime.trigger_check_update()
                imgui.same_line()

            if imgui.button("打开发布页"):
                self.runtime.open_release_page()
            imgui.same_line()
            if imgui.button("关闭"):
                imgui.close_current_popup()

            imgui.end_popup()

    # -------------------- Tab 2: Jobs & Pipeline --------------------
    def _render_jobs_tab(self, snap: StateSnapshot) -> None:
        avail = imgui.get_content_region_avail()
        left_w = max(440.0, avail.x * 0.52)

        if imgui.begin_child("JobsTablePane", imgui.ImVec2(left_w, 0.0), imgui.ChildFlags_.borders.value):
            flags = (
                imgui.TableFlags_.borders.value
                | imgui.TableFlags_.row_bg.value
                | imgui.TableFlags_.resizable.value
                | imgui.TableFlags_.scroll_y.value
            )
            if imgui.begin_table("JobsTable", 6, flags):
                imgui.table_setup_column("Job ID", imgui.TableColumnFlags_.width_fixed.value, 118)
                imgui.table_setup_column("类型", imgui.TableColumnFlags_.width_fixed.value, 95)
                imgui.table_setup_column("目标", imgui.TableColumnFlags_.width_stretch.value)
                imgui.table_setup_column("耗时", imgui.TableColumnFlags_.width_fixed.value, 65)
                imgui.table_setup_column("状态", imgui.TableColumnFlags_.width_fixed.value, 85)
                imgui.table_setup_column("操作", imgui.TableColumnFlags_.width_fixed.value, 68)
                imgui.table_headers_row()

                for job in snap.jobs:
                    imgui.table_next_row()
                    imgui.table_set_column_index(0)
                    is_sel = self.selected_job_id == job.job_id
                    if imgui.selectable(
                        job.job_id,
                        is_sel,
                        imgui.SelectableFlags_.span_all_columns.value
                        | imgui.SelectableFlags_.allow_overlap.value,
                    )[0]:
                        self.selected_job_id = job.job_id

                    imgui.table_set_column_index(1)
                    imgui.text(job.kind)
                    imgui.table_set_column_index(2)
                    imgui.text(job.target)
                    imgui.table_set_column_index(3)
                    imgui.text(f"{job.elapsed_sec:.1f}s")
                    imgui.table_set_column_index(4)
                    imgui.text_colored(_status_color(job.status), job.status)
                    imgui.table_set_column_index(5)
                    if job.status in ("queued", "running"):
                        if imgui.small_button(f"取消##{job.job_id}"):
                            self.runtime.trigger_cancel_job(job.job_id)
                            self._toast(f"正在取消 {job.job_id}")
                    else:
                        imgui.text_colored(COL_MUTED, "-")

                imgui.end_table()
        imgui.end_child()

        imgui.same_line()

        if imgui.begin_child("JobLogPane", imgui.ImVec2(0.0, 0.0), imgui.ChildFlags_.borders.value):
            sel_job = next((j for j in snap.jobs if j.job_id == self.selected_job_id), None)
            if sel_job is None and snap.jobs:
                sel_job = snap.jobs[0]
                self.selected_job_id = sel_job.job_id

            if sel_job is None:
                imgui.text_colored(COL_MUTED, "暂无异步任务。点击左侧任务可查看实时日志。")
            else:
                imgui.text_colored(COL_UNITY_CYAN, f"日志 // {sel_job.job_id} ({sel_job.kind})")
                imgui.same_line()
                _, self.job_autoscroll = imgui.checkbox("自动滚屏", self.job_autoscroll)
                imgui.same_line()
                if imgui.small_button("复制日志"):
                    imgui.set_clipboard_text("\n".join(sel_job.recent_logs))
                    self._toast("已复制任务日志")
                imgui.text_colored(COL_MUTED, f"目标: {sel_job.target} | 进度: {sel_job.progress or '-'}")
                if sel_job.error:
                    imgui.text_colored(COL_LED_RED, f"错误: {sel_job.error}")
                imgui.separator()
                if imgui.begin_child("JobLogScroll", imgui.ImVec2(0, 0)):
                    ps = self._push_font(self.font_small)
                    for ln in sel_job.recent_logs:
                        imgui.text_unformatted(ln)
                    if ps:
                        imgui.pop_font()
                    if self.job_autoscroll and imgui.get_scroll_y() >= imgui.get_scroll_max_y() - 20:
                        imgui.set_scroll_here_y(1.0)
                imgui.end_child()
        imgui.end_child()

    # -------------------- Tab 3: Live Audit Log --------------------
    def _render_audit_tab(self, snap: StateSnapshot) -> None:
        imgui.set_next_item_width(280)
        _, self.audit_filter = imgui.input_text_with_hint(
            "##AuditFilter", "过滤工具名 / 参数 / 错误...", self.audit_filter
        )
        imgui.same_line()
        _, self.audit_errors_only = imgui.checkbox("仅看 Error", self.audit_errors_only)
        imgui.same_line()
        _, self.audit_autoscroll = imgui.checkbox("自动滚屏##Audit", self.audit_autoscroll)
        imgui.same_line()
        if imgui.small_button("打开 Unity Editor.log"):
            ok = self.runtime.open_editor_log()
            self._toast("已打开 Editor.log" if ok else "未找到 Editor.log")

        kw = self.audit_filter.strip().lower()
        filtered = [
            e
            for e in snap.audit_logs
            if (not self.audit_errors_only or not e.ok)
            and (
                not kw
                or kw in e.tool_name.lower()
                or kw in e.args_summary.lower()
                or kw in e.error.lower()
            )
        ]

        flags = (
            imgui.TableFlags_.borders.value
            | imgui.TableFlags_.row_bg.value
            | imgui.TableFlags_.resizable.value
            | imgui.TableFlags_.scroll_y.value
        )
        if imgui.begin_table("AuditTable", 6, flags):
            imgui.table_setup_column("#", imgui.TableColumnFlags_.width_fixed.value, 50)
            imgui.table_setup_column("时间", imgui.TableColumnFlags_.width_fixed.value, 82)
            imgui.table_setup_column("工具名", imgui.TableColumnFlags_.width_fixed.value, 175)
            imgui.table_setup_column("参数摘要", imgui.TableColumnFlags_.width_stretch.value)
            imgui.table_setup_column("耗时", imgui.TableColumnFlags_.width_fixed.value, 76)
            imgui.table_setup_column("状态", imgui.TableColumnFlags_.width_fixed.value, 180)
            imgui.table_headers_row()

            for e in filtered[-500:]:
                imgui.table_next_row()
                imgui.table_set_column_index(0)
                imgui.text(str(e.seq))
                imgui.table_set_column_index(1)
                imgui.text(_fmt_time(e.timestamp))
                imgui.table_set_column_index(2)
                imgui.text_colored(COL_UNITY_CYAN, e.tool_name)
                imgui.table_set_column_index(3)
                imgui.text(e.args_summary)
                imgui.table_set_column_index(4)
                imgui.text(f"{e.duration_ms:.1f}ms")
                imgui.table_set_column_index(5)
                if e.ok:
                    imgui.text_colored(COL_LED_GREEN, "OK")
                else:
                    imgui.text_colored(COL_LED_RED, e.error or "ERROR")

            if self.audit_autoscroll and imgui.get_scroll_y() >= imgui.get_scroll_max_y() - 25:
                imgui.set_scroll_here_y(1.0)
            imgui.end_table()

    # -------------------- Tab 4: Settings & Whitelist --------------------
    def _render_settings_tab(self) -> None:
        imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.14, 0.34, 0.25, 1.0))
        imgui.push_style_color(imgui.Col_.border.value, COL_RELAY_MINT)
        if imgui.button("保存并应用到 config.toml"):
            self._save_draft("配置已保存并生效")
        imgui.pop_style_color(2)

        imgui.same_line()
        if imgui.button("放弃修改"):
            self._reload_draft()
            self._toast("已恢复原配置")
        imgui.same_line()
        _, self.show_token_plain = imgui.checkbox("显示明文 Token", self.show_token_plain)
        imgui.same_line()
        cfg_path = self.runtime.config_manager.path
        imgui.text_colored(COL_MUTED, f"文件: {cfg_path or '(未持久化)'}")

        tok = self._draft.server.bearer_token
        shown_tok = tok if self.show_token_plain else (tok[:6] + "*" * 16 + tok[-4:] if len(tok) > 12 else "******")
        imgui.text_colored(COL_MUTED, f"当前 Bearer Token: {shown_tok}")
        imgui.separator()

        if imgui.begin_child("SettingsScroll", imgui.ImVec2(0, 0), imgui.ChildFlags_.borders.value):
            if imgui.collapsing_header("工作区目录（AI 可读写文件夹，添加/删除自动保存）", imgui.TreeNodeFlags_.default_open.value):
                to_delete: list[str] = []
                for alias, root_path in list(self._draft.security.allowed_roots.items()):
                    imgui.push_id(f"root_{alias}")
                    imgui.text_colored(COL_UNITY_CYAN, f"@{alias}")
                    imgui.same_line(130)
                    imgui.set_next_item_width(440)
                    changed, new_val = imgui.input_text("##path", root_path)
                    if changed:
                        self._draft.security.allowed_roots[alias] = new_val
                        self._draft_dirty = True
                    imgui.same_line()
                    if imgui.small_button("浏览"):
                        self._picker.pick_folder(f"settings_root:{alias}", f"重新选择 @{alias} 工作区目录", root_path)
                    imgui.same_line()
                    if imgui.small_button("删除"):
                        to_delete.append(alias)
                    imgui.pop_id()
                if to_delete:
                    for alias in to_delete:
                        del self._draft.security.allowed_roots[alias]
                    self._save_draft("已删除工作区目录并保存生效")

                imgui.set_next_item_width(120)
                _, self._new_root_alias = imgui.input_text_with_hint("##new_alias", "别名如 project", self._new_root_alias)
                imgui.same_line()
                imgui.set_next_item_width(370)
                _, self._new_root_path = imgui.input_text_with_hint("##new_path", "点右侧 [浏览] 选择工作区目录", self._new_root_path)
                imgui.same_line()
                if imgui.button("浏览##new_ws"):
                    self._picker.pick_folder("settings_new_workspace", "选择工作区目录")
                imgui.same_line()
                imgui.push_style_color(imgui.Col_.border.value, COL_RELAY_MINT)
                if imgui.button("添加并保存"):
                    rp = self._new_root_path.strip()
                    if rp:
                        al = self._new_root_alias.strip().lstrip("@") or self._derive_workspace_alias(
                            rp, self._draft.security.allowed_roots
                        )
                        self._draft.security.allowed_roots[al] = rp
                        self._new_root_alias = ""
                        self._new_root_path = ""
                        self._save_draft(f"已添加工作区 @{al} 并保存生效")
                    else:
                        self._toast("请先点 [浏览] 选择一个文件夹")
                imgui.pop_style_color(1)

            if imgui.collapsing_header("Blender 与 Python 无头算力", imgui.TreeNodeFlags_.default_open.value):
                imgui.set_next_item_width(480)
                ch, val = imgui.input_text("blender.exe 路径", self._draft.compute.blender_exe)
                if ch:
                    self._draft.compute.blender_exe = val
                    self._draft_dirty = True
                imgui.same_line()
                if imgui.small_button("浏览##set_bld"):
                    self._picker.pick_file("blender_exe", "选择 blender.exe", "Blender (blender.exe)|blender.exe|Executable (*.exe)|*.exe|All files (*.*)|*.*")
                ch, iv = imgui.slider_int("Blender 最大并发数", self._draft.compute.blender_max_concurrency, 1, 8)
                if ch:
                    self._draft.compute.blender_max_concurrency = iv
                    self._draft_dirty = True
                imgui.set_next_item_width(480)
                ch, val = imgui.input_text("自定义 Python (留空=内置3.12)", self._draft.compute.python_exe)
                if ch:
                    self._draft.compute.python_exe = val
                    self._draft_dirty = True
                imgui.same_line()
                if imgui.small_button("浏览##set_py"):
                    self._picker.pick_file("python_exe", "选择 python.exe", "Python (python.exe)|python.exe|Executable (*.exe)|*.exe|All files (*.*)|*.*")
                ch, bv = imgui.checkbox("允许远程调用 python_eval", self._draft.compute.enable_python_eval)
                if ch:
                    self._draft.compute.enable_python_eval = bv
                    self._draft_dirty = True

            if imgui.collapsing_header("Unity 编排与实时 Blender MCP", imgui.TreeNodeFlags_.default_open.value):
                imgui.set_next_item_width(480)
                ch, val = imgui.input_text("本地 Unity MCP URL", self._draft.unity.mcp_url)
                if ch:
                    self._draft.unity.mcp_url = val
                    self._draft_dirty = True
                imgui.set_next_item_width(480)
                ch, val = imgui.input_text("Unity Editor.log 路径", self._draft.unity.editor_log_path)
                if ch:
                    self._draft.unity.editor_log_path = val
                    self._draft_dirty = True
                imgui.same_line()
                if imgui.small_button("浏览##set_ulog"):
                    self._picker.pick_file("editor_log", "选择 Unity Editor.log", "Log files (*.log)|*.log|All files (*.*)|*.*")
                ch, bv = imgui.checkbox("启用实时 Blender MCP 插件透传 (默认 tcp://127.0.0.1:9876)", self._draft.blender_live.enabled)
                if ch:
                    self._draft.blender_live.enabled = bv
                    self._draft_dirty = True
                if self._draft.blender_live.enabled:
                    imgui.set_next_item_width(480)
                    ch, val = imgui.input_text("Blender Live 地址", self._draft.blender_live.mcp_url)
                    if ch:
                        self._draft.blender_live.mcp_url = val
                        self._draft_dirty = True

            if imgui.collapsing_header("远端服务器穿透配置 (Relay / Cloudflare)", imgui.TreeNodeFlags_.default_open.value):
                modes = ["local", "relay", "cloudflare"]
                cur_idx = modes.index(self._draft.tunnel.mode) if self._draft.tunnel.mode in modes else 0
                ch, new_idx = imgui.combo("穿透模式", cur_idx, modes)
                if ch:
                    self._draft.tunnel.mode = modes[new_idx]  # type: ignore[assignment]
                    self._draft_dirty = True

                if self._draft.tunnel.mode == "relay":
                    ch, val = imgui.input_text("Relay WSS URL (wss://.../ws/host)", self._draft.tunnel.relay.ws_url)
                    if ch:
                        self._draft.tunnel.relay.ws_url = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("公网 MCP URL (https://.../mcp)", self._draft.tunnel.relay.public_url)
                    if ch:
                        self._draft.tunnel.relay.public_url = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("X-Host-Token", self._draft.tunnel.relay.host_token, imgui.InputTextFlags_.password.value)
                    if ch:
                        self._draft.tunnel.relay.host_token = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("X-Host-Id", self._draft.tunnel.relay.host_id)
                    if ch:
                        self._draft.tunnel.relay.host_id = val
                        self._draft_dirty = True

                elif self._draft.tunnel.mode == "cloudflare":
                    ch, val = imgui.input_text("cloudflared 可执行文件", self._draft.tunnel.cloudflare.executable)
                    if ch:
                        self._draft.tunnel.cloudflare.executable = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("Named Tunnel Token (留空=Quick Tunnel)", self._draft.tunnel.cloudflare.token, imgui.InputTextFlags_.password.value)
                    if ch:
                        self._draft.tunnel.cloudflare.token = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("固定公网 URL (可选)", self._draft.tunnel.cloudflare.public_url)
                    if ch:
                        self._draft.tunnel.cloudflare.public_url = val
                        self._draft_dirty = True

        imgui.end_child()


def _snap_to_pixel_grid(target_px: float, dpi_scale: float, grid: float = 12.0) -> float:
    """Snap logical font size so (logical * dpi_scale) lands on an exact integer multiple of 12px."""
    d = max(1.0, float(dpi_scale))
    phys = max(grid, round((target_px * d) / grid) * grid)
    return phys / d


def _configure_pixel_fonts(app: MonitorApp, cfg: AppConfig) -> None:
    font_path = _find_pixel_font(cfg.ui.font_path)
    if font_path:
        dpi_scale = 1.0
        try:
            dpi_scale = max(1.0, float(hello_imgui.dpi_window_size_factor()))
        except Exception:
            dpi_scale = 1.0

        is_pixel_otf = "fusion-pixel" in Path(font_path).name.lower()
        params = hello_imgui.FontLoadingParams()
        params.inside_assets = False
        params.font_config.pixel_snap_h = True
        if is_pixel_otf:
            params.font_config.oversample_h = 1
            params.font_config.oversample_v = 1
            params.font_config.font_loader_flags = _FT_MONOCHROME | _FT_MONO_HINTING
            small_sz = _snap_to_pixel_grid(12.0, dpi_scale, 12.0)
            body_sz = _snap_to_pixel_grid(14.0 if dpi_scale >= 1.2 else 12.0, dpi_scale, 12.0)
            title_sz = _snap_to_pixel_grid(24.0, dpi_scale, 12.0)
        else:
            small_sz = 13.0
            body_sz = float(cfg.ui.font_size)
            title_sz = 24.0

        base_font = hello_imgui.load_font(font_path, body_sz, params)
        app.font_body = (base_font, body_sz)
        app.font_small = (base_font, small_sz)
        app.font_title = (base_font, title_sz)
    else:
        hello_imgui.imgui_default_settings.load_default_font_with_font_awesome_icons()


def run_monitor_ui(runtime: HostRuntime) -> None:
    """Launch the Dear ImGui pixel workbench monitor on the calling thread at 60 FPS."""
    cfg = runtime.config_manager.get()
    app = MonitorApp(runtime)

    runner_params = hello_imgui.RunnerParams()
    runner_params.app_window_params.window_title = cfg.ui.window_title
    runner_params.app_window_params.window_geometry.size = (
        cfg.ui.window_width,
        cfg.ui.window_height,
    )
    if str(Path.cwd()).startswith("\\\\"):
        runner_params.ini_disable = True
    else:
        runner_params.ini_folder_type = hello_imgui.IniFolderType.app_user_config_folder
        runner_params.ini_filename = "unity_blender_mcp_imgui.ini"
    runner_params.imgui_window_params.default_imgui_window_type = (
        hello_imgui.DefaultImGuiWindowType.provide_full_screen_window
    )
    runner_params.fps_idling.enable_idling = False

    def _gui_loop() -> None:
        if runtime.ui_exit_requested.is_set():
            runner_params.app_shall_exit = True
            return
        app.render_frame()

    runner_params.callbacks.load_additional_fonts = lambda: _configure_pixel_fonts(app, cfg)
    runner_params.callbacks.post_init = lambda: _apply_windows_window_icon(cfg.ui.window_title)
    runner_params.callbacks.show_gui = _gui_loop

    addons = immapp.AddOnsParams()
    immapp.run(runner_params=runner_params, add_ons_params=addons)
