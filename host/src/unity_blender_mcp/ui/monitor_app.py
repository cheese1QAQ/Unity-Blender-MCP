"""Dear ImGui 60 FPS desktop monitor and control panel (imgui-bundle + ImPlot)."""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from imgui_bundle import hello_imgui, imgui, immapp, implot

from ..config import AppConfig
from ..runtime import HostRuntime
from ..state import StateSnapshot

# Color palette (RGBA float tuples)
COL_GREEN = imgui.ImVec4(0.20, 0.85, 0.45, 1.0)
COL_YELLOW = imgui.ImVec4(0.95, 0.78, 0.22, 1.0)
COL_RED = imgui.ImVec4(0.95, 0.30, 0.30, 1.0)
COL_BLUE = imgui.ImVec4(0.35, 0.70, 0.98, 1.0)
COL_MUTED = imgui.ImVec4(0.62, 0.65, 0.70, 1.0)
COL_ORANGE = imgui.ImVec4(0.98, 0.56, 0.20, 1.0)


def _find_cjk_font(preferred: str = "") -> str | None:
    candidates: list[str] = []
    if preferred:
        candidates.append(preferred)
    if os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates.extend(
            [
                str(win_fonts / "msyh.ttc"),
                str(win_fonts / "msyh.ttf"),
                str(win_fonts / "simhei.ttf"),
                str(win_fonts / "simsun.ttc"),
                str(win_fonts / "segoeui.ttf"),
            ]
        )
    else:
        candidates.extend(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ]
        )
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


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
    if s in ("running", "connected", "online", "succeeded"):
        return COL_GREEN
    if s in ("connecting", "compiling", "busy", "queued", "paused", "starting"):
        return COL_YELLOW
    if s in ("disabled", "unknown"):
        return COL_MUTED
    return COL_RED


class MonitorApp:
    """Stateful Dear ImGui renderer; reads only thread-safe snapshots on the 60 FPS main thread."""

    def __init__(self, runtime: HostRuntime) -> None:
        self.runtime = runtime
        self.selected_job_id: str = ""
        self.job_autoscroll: bool = True
        self.audit_filter: str = ""
        self.audit_errors_only: bool = False
        self.audit_autoscroll: bool = True
        self.show_token_plain: bool = False

        self._toast_msg: str = ""
        self._toast_until: float = 0.0

        # Editable settings draft (synced on demand so we never block on disk during frame render)
        self._draft: AppConfig = runtime.config_manager.get()
        self._new_root_alias: str = ""
        self._new_root_path: str = ""
        self._draft_dirty: bool = False

    def _toast(self, msg: str, duration: float = 3.0) -> None:
        self._toast_msg = msg
        self._toast_until = time.time() + duration

    def _reload_draft(self) -> None:
        self._draft = self.runtime.config_manager.get()
        self._draft_dirty = False

    # -------------------- Main Frame Entry --------------------
    def render_frame(self) -> None:
        snap = self.runtime.state.snapshot()
        self._render_header(snap)
        imgui.separator()

        if imgui.begin_tab_bar("MainTabs"):
            if imgui.begin_tab_item("总览 (Overview)")[0]:
                self._render_overview_tab(snap)
                imgui.end_tab_item()

            active_jobs = sum(1 for j in snap.jobs if j.status in ("queued", "running"))
            jobs_label = f"任务队列 Jobs ({active_jobs}/{len(snap.jobs)})###JobsTab"
            if imgui.begin_tab_item(jobs_label)[0]:
                self._render_jobs_tab(snap)
                imgui.end_tab_item()

            err_count = sum(1 for a in snap.audit_logs if not a.ok)
            audit_label = f"实时审计 Audit ({len(snap.audit_logs)}, Err:{err_count})###AuditTab"
            if imgui.begin_tab_item(audit_label)[0]:
                self._render_audit_tab(snap)
                imgui.end_tab_item()

            settings_label = (
                "配置与白名单 Settings *###SettingsTab"
                if self._draft_dirty
                else "配置与白名单 Settings###SettingsTab"
            )
            if imgui.begin_tab_item(settings_label)[0]:
                self._render_settings_tab()
                imgui.end_tab_item()

            imgui.end_tab_bar()

    # -------------------- 1. Top Status Header --------------------
    def _render_header(self, snap: StateSnapshot) -> None:
        # Determine master health indicator
        if snap.server_status.startswith("error") or snap.server_status == "stopped":
            dot_col, state_txt = COL_RED, snap.server_status.upper()
        elif snap.paused:
            dot_col, state_txt = COL_YELLOW, "PAUSED"
        elif snap.tunnel.mode != "local" and snap.tunnel.state in ("connecting", "disconnected"):
            dot_col, state_txt = COL_YELLOW, f"TUNNEL {snap.tunnel.state.upper()}"
        elif snap.tunnel.mode != "local" and snap.tunnel.state == "error":
            dot_col, state_txt = COL_RED, "TUNNEL ERROR"
        else:
            dot_col, state_txt = COL_GREEN, "RUNNING"

        imgui.text_colored(dot_col, f"● {state_txt}")
        imgui.same_line()
        imgui.text_colored(COL_MUTED, f"| 本地: {snap.local_url}")
        imgui.same_line()
        mode_map = {
            "local": "Local Only",
            "cloudflare": "Cloudflare Tunnel",
            "relay": "Self-Hosted Relay",
        }
        imgui.text_colored(COL_BLUE, f"| 模式: {mode_map.get(snap.tunnel.mode, snap.tunnel.mode)}")
        imgui.same_line()
        rtt_txt = f"{snap.tunnel.rtt_ms:.0f} ms" if snap.tunnel.rtt_ms is not None else "-"
        imgui.text(f"| RTT: {rtt_txt}")
        imgui.same_line()
        imgui.text_colored(COL_MUTED, f"| 运行: {_fmt_uptime(snap.started_at)}")
        if snap.read_only:
            imgui.same_line()
            imgui.text_colored(COL_ORANGE, "[READ-ONLY]")

        # Action button row
        if snap.paused:
            imgui.push_style_color(imgui.Col_.button.value, COL_YELLOW)
            imgui.push_style_color(imgui.Col_.text.value, imgui.ImVec4(0.1, 0.1, 0.1, 1.0))
            if imgui.button("恢复接收 (Resume)"):
                self.runtime.toggle_pause()
                self._toast("已恢复接收外部 MCP 请求")
            imgui.pop_style_color(2)
        else:
            if imgui.button("暂停接收 (Pause)"):
                self.runtime.toggle_pause()
                self._toast("已暂停接收外部 MCP 请求 (返回 503)")

        imgui.same_line()
        if snap.read_only:
            imgui.push_style_color(imgui.Col_.button.value, COL_ORANGE)
            imgui.push_style_color(imgui.Col_.text.value, imgui.ImVec4(0.1, 0.1, 0.1, 1.0))
            if imgui.button("退出只读 (Read-Only ON)"):
                self.runtime.toggle_read_only()
                self._toast("已关闭只读模式，允许写入与执行")
            imgui.pop_style_color(2)
        else:
            if imgui.button("切换只读模式 (Read-Only)"):
                self.runtime.toggle_read_only()
                self._toast("已开启只读模式，已拦截所有修改类工具")

        imgui.same_line()
        imgui.push_style_color(imgui.Col_.button.value, imgui.ImVec4(0.75, 0.18, 0.18, 1.0))
        imgui.push_style_color(imgui.Col_.button_hovered.value, imgui.ImVec4(0.90, 0.24, 0.24, 1.0))
        if imgui.button("紧急停止全部任务 (Kill All)"):
            self.runtime.trigger_kill_all()
            self._toast("已发出全部任务强杀指令 (Kill All)")
        imgui.pop_style_color(2)

        imgui.same_line()
        if imgui.button("复制公网 MCP URL"):
            url = self.runtime.get_effective_mcp_url()
            imgui.set_clipboard_text(url)
            self._toast(f"已复制 MCP URL: {url}")

        imgui.same_line()
        if imgui.button("轮换 Bearer Token"):
            tok = self.runtime.rotate_bearer_token()
            imgui.set_clipboard_text(tok)
            self._reload_draft()
            self._toast("已生成新 Bearer Token 并持久化 + 复制到剪贴板")

        imgui.same_line()
        if imgui.button("复制 Token"):
            tok = self.runtime.config_manager.get().server.bearer_token
            imgui.set_clipboard_text(tok)
            self._toast("已复制当前 Bearer Token 到剪贴板")

        imgui.same_line()
        _, self.show_token_plain = imgui.checkbox("显示明文 Token", self.show_token_plain)

        tok = self.runtime.config_manager.get().server.bearer_token
        shown_tok = tok if self.show_token_plain else (tok[:6] + "•" * 16 + tok[-4:] if len(tok) > 12 else "••••••")
        imgui.text_colored(COL_MUTED, f"Bearer Token: {shown_tok}")

        if self._toast_msg and time.time() < self._toast_until:
            imgui.same_line()
            imgui.text_colored(COL_GREEN, f"  [{self._toast_msg}]")

    # -------------------- 2 & 3. Overview Tab (Tunnel + Unity/Blender) --------------------
    def _render_overview_tab(self, snap: StateSnapshot) -> None:
        avail = imgui.get_content_region_avail()
        half_w = max(320.0, (avail.x - 12.0) * 0.5)

        # Left column: Tunnel & Auth + Metrics Plot
        if imgui.begin_child("TunnelPanel", imgui.ImVec2(half_w, 0.0), imgui.ChildFlags_.borders.value):
            imgui.text_colored(COL_BLUE, "连接与穿透 (Tunnel & Auth)")
            imgui.separator()

            t = snap.tunnel
            imgui.text("穿透模式:")
            imgui.same_line(140)
            imgui.text(t.mode)

            imgui.text("连接状态:")
            imgui.same_line(140)
            imgui.text_colored(_status_color(t.state), t.state.upper())

            imgui.text("MCP 公网入口:")
            imgui.same_line(140)
            imgui.text_wrapped(t.public_url or snap.local_url)

            imgui.text("重连次数:")
            imgui.same_line(140)
            imgui.text(str(t.reconnect_count))

            imgui.text("最近心跳:")
            imgui.same_line(140)
            if t.last_heartbeat_ts:
                age = max(0.0, time.time() - t.last_heartbeat_ts)
                imgui.text(f"{_fmt_time(t.last_heartbeat_ts)} ({age:.1f}s 前)")
            else:
                imgui.text_colored(COL_MUTED, "-")

            imgui.text("活跃远程请求:")
            imgui.same_line(140)
            imgui.text(f"{t.active_sessions}  (累计: {t.total_requests})")

            imgui.text("图片回传流量:")
            imgui.same_line(140)
            mb = t.image_bytes_sent / (1024.0 * 1024.0)
            imgui.text(f"{mb:.2f} MB")

            if t.last_error:
                imgui.text_colored(COL_RED, f"错误: {t.last_error}")

            if t.mode != "local":
                if imgui.button("重连 / 重启隧道"):
                    self.runtime.trigger_restart_tunnel()
                    self._toast("已触发隧道重连")

            imgui.spacing()
            imgui.separator()
            imgui.text_colored(COL_BLUE, "实时遥测曲线 (RTT ms / 活跃任务)")
            if snap.metrics and len(snap.metrics) >= 2:
                xs = np.arange(len(snap.metrics), dtype=np.float64)
                rtts = np.array([m.rtt_ms for m in snap.metrics], dtype=np.float64)
                jobs_arr = np.array([float(m.running_jobs) for m in snap.metrics], dtype=np.float64)
                if implot.begin_plot("##MetricsPlot", imgui.ImVec2(-1, 210)):
                    implot.setup_axes("时间 (秒)", "数值")
                    implot.plot_line("Tunnel RTT (ms)", xs, rtts)
                    implot.plot_line("运行中任务数", xs, jobs_arr)
                    implot.end_plot()
            else:
                imgui.text_colored(COL_MUTED, "采集遥测数据中...")

        imgui.end_child()
        imgui.same_line()

        # Right column: Unity Bridge + Blender CLI Pool
        if imgui.begin_child("EnginePanel", imgui.ImVec2(0.0, 0.0), imgui.ChildFlags_.borders.value):
            u = snap.unity
            imgui.text_colored(COL_BLUE, "Unity Orchestrator (全局单线程互斥锁)")
            imgui.separator()

            imgui.text("桥接状态:")
            imgui.same_line(130)
            imgui.text_colored(_status_color(u.status), u.status.upper())
            imgui.same_line()
            imgui.text_colored(COL_MUTED, f"({u.mcp_url})")

            imgui.text("当前场景:")
            imgui.same_line(130)
            dirty_tag = ""
            if u.is_dirty is True:
                dirty_tag = " [DIRTY]"
            elif u.is_dirty is False:
                dirty_tag = " [CLEAN]"
            imgui.text(f"{u.active_scene or '-'}{dirty_tag}")

            imgui.text("互斥锁持有者:")
            imgui.same_line(130)
            if u.lock_holder:
                imgui.text_colored(COL_YELLOW, u.lock_holder)
            else:
                imgui.text_colored(COL_GREEN, "空闲 (Idle)")

            imgui.text("等待队列长度:")
            imgui.same_line(130)
            imgui.text(str(len(u.lock_queue)))
            if u.lock_queue:
                for q_idx, item in enumerate(u.lock_queue[:5], start=1):
                    imgui.text_colored(COL_MUTED, f"   #{q_idx} {item}")

            imgui.text("Editor.log:")
            imgui.same_line(130)
            imgui.text_wrapped(f"{u.editor_log_path or '-'} (行偏移: {u.editor_log_offset})")

            if u.last_error:
                imgui.text_colored(COL_RED, f"最近异常: {u.last_error[:180]}")

            if imgui.button("测试 Unity 连通"):
                self.runtime.trigger_probe_unity()
                self._toast("正在探测本地 Unity MCP...")
            imgui.same_line()
            if imgui.button("打开 Editor.log"):
                ok = self.runtime.open_editor_log()
                self._toast("已打开 Editor.log" if ok else "未找到 Editor.log 文件")

            imgui.spacing()
            imgui.separator()
            b = snap.blender
            imgui.text_colored(COL_BLUE, "Blender CLI 无头算力池 (Bounded Semaphore)")
            imgui.separator()

            ratio = b.running_count / max(1, b.max_concurrency)
            imgui.progress_bar(ratio, imgui.ImVec2(-1, 22), f"并发占用: {b.running_count} / {b.max_concurrency}")

            imgui.text("可执行路径:")
            imgui.same_line(130)
            imgui.text_wrapped(b.blender_exe or "-")

            imgui.text("版本检测:")
            imgui.same_line(130)
            imgui.text_colored(
                COL_GREEN if b.blender_version and not b.blender_version.startswith(("not", "error")) else COL_YELLOW,
                b.blender_version or "未检测",
            )

            if imgui.button("重新检测 Blender 版本"):
                self.runtime.trigger_detect_blender()
                self._toast("正在检测 Blender 版本...")

            imgui.text("当前运行脚本:")
            if b.active_scripts:
                for sc in b.active_scripts:
                    imgui.bullet_text(sc)
            else:
                imgui.text_colored(COL_MUTED, "  (当前无 Blender 子进程运行)")

        imgui.end_child()

    # -------------------- 4. Jobs & Pipeline Tab --------------------
    def _render_jobs_tab(self, snap: StateSnapshot) -> None:
        avail = imgui.get_content_region_avail()
        left_w = max(460.0, avail.x * 0.52)

        if imgui.begin_child("JobsTablePane", imgui.ImVec2(left_w, 0.0), imgui.ChildFlags_.borders.value):
            flags = (
                imgui.TableFlags_.borders.value
                | imgui.TableFlags_.row_bg.value
                | imgui.TableFlags_.resizable.value
                | imgui.TableFlags_.scroll_y.value
            )
            if imgui.begin_table("JobsTable", 6, flags):
                imgui.table_setup_column("Job ID", imgui.TableColumnFlags_.width_fixed.value, 110)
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
                        if imgui.small_button(f"Cancel##{job.job_id}"):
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
                imgui.text_colored(COL_MUTED, "暂无异步任务记录。点击左侧任意任务可实时查看日志。")
            else:
                imgui.text_colored(COL_BLUE, f"任务日志: {sel_job.job_id} ({sel_job.kind})")
                imgui.same_line()
                _, self.job_autoscroll = imgui.checkbox("自动滚屏", self.job_autoscroll)
                imgui.same_line()
                if imgui.small_button("复制日志"):
                    imgui.set_clipboard_text("\n".join(sel_job.recent_logs))
                    self._toast("已复制任务日志到剪贴板")
                imgui.text_colored(COL_MUTED, f"目标: {sel_job.target} | 进度: {sel_job.progress or '-'}")
                if sel_job.error:
                    imgui.text_colored(COL_RED, f"错误: {sel_job.error}")
                imgui.separator()
                if imgui.begin_child("JobLogScroll", imgui.ImVec2(0, 0)):
                    for ln in sel_job.recent_logs:
                        imgui.text_unformatted(ln)
                    if self.job_autoscroll and imgui.get_scroll_y() >= imgui.get_scroll_max_y() - 20:
                        imgui.set_scroll_here_y(1.0)
                imgui.end_child()
        imgui.end_child()

    # -------------------- 5. Live Audit Log Tab --------------------
    def _render_audit_tab(self, snap: StateSnapshot) -> None:
        imgui.set_next_item_width(280)
        _, self.audit_filter = imgui.input_text_with_hint(
            "##AuditFilter", "关键词过滤 (工具名/参数/错误)...", self.audit_filter
        )
        imgui.same_line()
        _, self.audit_errors_only = imgui.checkbox("仅看 Error", self.audit_errors_only)
        imgui.same_line()
        _, self.audit_autoscroll = imgui.checkbox("自动滚屏##Audit", self.audit_autoscroll)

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
            imgui.table_setup_column("时间", imgui.TableColumnFlags_.width_fixed.value, 78)
            imgui.table_setup_column("工具名", imgui.TableColumnFlags_.width_fixed.value, 165)
            imgui.table_setup_column("参数摘要", imgui.TableColumnFlags_.width_stretch.value)
            imgui.table_setup_column("耗时", imgui.TableColumnFlags_.width_fixed.value, 72)
            imgui.table_setup_column("结果", imgui.TableColumnFlags_.width_fixed.value, 180)
            imgui.table_headers_row()

            for e in filtered[-500:]:
                imgui.table_next_row()
                imgui.table_set_column_index(0)
                imgui.text(str(e.seq))
                imgui.table_set_column_index(1)
                imgui.text(_fmt_time(e.timestamp))
                imgui.table_set_column_index(2)
                imgui.text_colored(COL_BLUE, e.tool_name)
                imgui.table_set_column_index(3)
                imgui.text(e.args_summary)
                imgui.table_set_column_index(4)
                imgui.text(f"{e.duration_ms:.1f}ms")
                imgui.table_set_column_index(5)
                if e.ok:
                    imgui.text_colored(COL_GREEN, "OK")
                else:
                    imgui.text_colored(COL_RED, e.error or "ERROR")

            if self.audit_autoscroll and imgui.get_scroll_y() >= imgui.get_scroll_max_y() - 25:
                imgui.set_scroll_here_y(1.0)
            imgui.end_table()

    # -------------------- 6. Settings & Whitelist Tab --------------------
    def _render_settings_tab(self) -> None:
        if imgui.button("保存并应用到 config.toml"):
            try:
                self.runtime.config_manager.replace(self._draft, persist=True)
                self._draft_dirty = False
                self._toast("配置已保存并热生效（修改端口/隧道模式可点击重连或重启）")
            except Exception as exc:
                self._toast(f"保存失败: {exc}", duration=5.0)
        imgui.same_line()
        if imgui.button("放弃修改并重新加载"):
            self._reload_draft()
            self._toast("已重新加载当前配置")
        imgui.same_line()
        cfg_path = self.runtime.config_manager.path
        imgui.text_colored(COL_MUTED, f"配置文件: {cfg_path or '(未持久化)'}")
        imgui.separator()

        if imgui.begin_child("SettingsScroll", imgui.ImVec2(0, 0)):
            # --- Security Allowed Roots ---
            if imgui.collapsing_header("安全目录白名单 (allowed_roots)", imgui.TreeNodeFlags_.default_open.value):
                to_delete: list[str] = []
                for alias, root_path in list(self._draft.security.allowed_roots.items()):
                    imgui.push_id(f"root_{alias}")
                    imgui.text_colored(COL_BLUE, f"@{alias}")
                    imgui.same_line(130)
                    imgui.set_next_item_width(480)
                    changed, new_val = imgui.input_text("##path", root_path)
                    if changed:
                        self._draft.security.allowed_roots[alias] = new_val
                        self._draft_dirty = True
                    imgui.same_line()
                    if imgui.small_button("删除"):
                        to_delete.append(alias)
                    imgui.pop_id()
                for alias in to_delete:
                    del self._draft.security.allowed_roots[alias]
                    self._draft_dirty = True

                imgui.set_next_item_width(120)
                _, self._new_root_alias = imgui.input_text_with_hint("##new_alias", "别名如 project", self._new_root_alias)
                imgui.same_line()
                imgui.set_next_item_width(420)
                _, self._new_root_path = imgui.input_text_with_hint("##new_path", "宿主机绝对路径如 E:/MyUnityProj", self._new_root_path)
                imgui.same_line()
                if imgui.button("添加白名单目录"):
                    al = self._new_root_alias.strip().lstrip("@")
                    rp = self._new_root_path.strip()
                    if al and rp:
                        self._draft.security.allowed_roots[al] = rp
                        self._new_root_alias = ""
                        self._new_root_path = ""
                        self._draft_dirty = True

            # --- Compute (Blender & Python) ---
            if imgui.collapsing_header("无头算力与权限 (Blender & Python)", imgui.TreeNodeFlags_.default_open.value):
                ch, val = imgui.input_text("blender.exe 路径", self._draft.compute.blender_exe)
                if ch:
                    self._draft.compute.blender_exe = val
                    self._draft_dirty = True
                ch, iv = imgui.slider_int("Blender 最大并发数", self._draft.compute.blender_max_concurrency, 1, 8)
                if ch:
                    self._draft.compute.blender_max_concurrency = iv
                    self._draft_dirty = True
                ch, val = imgui.input_text("受控 Python 解释器 (留空=当前)", self._draft.compute.python_exe)
                if ch:
                    self._draft.compute.python_exe = val
                    self._draft_dirty = True
                ch, bv = imgui.checkbox("允许远程调用 python_eval", self._draft.compute.enable_python_eval)
                if ch:
                    self._draft.compute.enable_python_eval = bv
                    self._draft_dirty = True

            # --- Unity & Blender Live ---
            if imgui.collapsing_header("Unity Orchestrator 与可选 Live Blender", imgui.TreeNodeFlags_.default_open.value):
                ch, val = imgui.input_text("本地 Unity MCP URL", self._draft.unity.mcp_url)
                if ch:
                    self._draft.unity.mcp_url = val
                    self._draft_dirty = True
                ch, val = imgui.input_text("Unity Editor.log 路径", self._draft.unity.editor_log_path)
                if ch:
                    self._draft.unity.editor_log_path = val
                    self._draft_dirty = True
                ch, bv = imgui.checkbox("启用交互式 Blender Live MCP 透传", self._draft.blender_live.enabled)
                if ch:
                    self._draft.blender_live.enabled = bv
                    self._draft_dirty = True
                if self._draft.blender_live.enabled:
                    ch, val = imgui.input_text("Blender Live MCP URL", self._draft.blender_live.mcp_url)
                    if ch:
                        self._draft.blender_live.mcp_url = val
                        self._draft_dirty = True

            # --- Tunnel Settings ---
            if imgui.collapsing_header("内网穿透配置 (Cloudflare Tunnel / Self-Hosted Relay)", imgui.TreeNodeFlags_.default_open.value):
                modes = ["local", "cloudflare", "relay"]
                cur_idx = modes.index(self._draft.tunnel.mode) if self._draft.tunnel.mode in modes else 0
                ch, new_idx = imgui.combo("穿透模式", cur_idx, modes)
                if ch:
                    self._draft.tunnel.mode = modes[new_idx]  # type: ignore[assignment]
                    self._draft_dirty = True

                if self._draft.tunnel.mode == "cloudflare":
                    ch, val = imgui.input_text("cloudflared 可执行文件", self._draft.tunnel.cloudflare.executable)
                    if ch:
                        self._draft.tunnel.cloudflare.executable = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("Named Tunnel Token (留空=临时 Quick Tunnel)", self._draft.tunnel.cloudflare.token, imgui.InputTextFlags_.password.value)
                    if ch:
                        self._draft.tunnel.cloudflare.token = val
                        self._draft_dirty = True
                    ch, val = imgui.input_text("固定公网 URL (可选)", self._draft.tunnel.cloudflare.public_url)
                    if ch:
                        self._draft.tunnel.cloudflare.public_url = val
                        self._draft_dirty = True

                elif self._draft.tunnel.mode == "relay":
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

        imgui.end_child()


def run_monitor_ui(runtime: HostRuntime) -> None:
    """Launch the Dear ImGui main window on the calling thread at 60 FPS."""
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
    runner_params.fps_idling.enable_idling = False  # Keep crisp live telemetry updates

    font_path = _find_cjk_font(cfg.ui.font_path)

    def _load_fonts() -> None:
        if font_path:
            params = hello_imgui.FontLoadingParams()
            params.inside_assets = False
            hello_imgui.load_font(font_path, cfg.ui.font_size, params)
        else:
            hello_imgui.imgui_default_settings.load_default_font_with_font_awesome_icons()

    runner_params.callbacks.load_additional_fonts = _load_fonts
    runner_params.callbacks.show_gui = app.render_frame

    addons = immapp.AddOnsParams()
    addons.with_implot = True

    immapp.run(runner_params=runner_params, add_ons_params=addons)
