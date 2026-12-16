"""Main window: wires the panels, preview browser, project state and render queue."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    APP_NAME,
    APP_VERSION,
    DEMO_PROJECT_DIR,
    PREVIEW_QUALITY,
    PREVIEW_QUALITY_LABELS,
    AppSettings,
    settings_dir,
)
from core.animation_controller import MODE_DESCRIPTIONS
from core.ai_manager import AIManager, DEFAULT_MODELS, CUSTOM_BASE_URLS
from core.ai.prompt_manager import build_user_prompt, inspect_project
from core.asset_manager import AssetItem
from core.browser_manager import BrowserManager
from core import aspect_ratio
from core.export_settings import ExportSettings
from core.local_server import LocalServer
from core.project_loader import ProjectImportError, import_project, validate_project
from core.project_manager import MotionForgeProject
from core.render_queue import JobStatus, RenderJob, RenderQueue
from core.timeline_interaction import SeekCoalescer
from ui.ai_settings_dialog import AISettingsDialog
from ui.motion_rules_dialog import MotionRulesDialog
from core.ai.style_presets import BUILTIN_PRESETS
from core.ai.rule_engine import StylePresetStore
from ui.asset_panel import AssetPanel
from ui.dialogs import HelpDialog, NewProjectDialog
from ui.export_dialog import ExportDialog
from ui.inspector_panel import InspectorPanel
from ui.preview_panel import PreviewPanel
from ui.render_queue_panel import BottomPanel, BottomWorkspace, SingleTabPanel
from ui.resource_monitor import ResourceSampler
from ui.settings_dialog import SettingsDialog
from ui.settings_layout import fit_buttons, fit_dialog_to_screen, install_wheel_guard
from ui.top_bar import TopBar
from ui.workspace_layout import install_docks
from utils import governor
from utils.ffmpeg_utils import FfmpegInfo, detect_ffmpeg
from utils.logger import get_logger
from utils.system_info import collect_system_info
from workers.ai_generation_worker import AIGenerationWorker
from workers.render_worker import RenderWorker

log = get_logger("main")


class SceneEditorBridge(QObject):
    """QWebChannel object the in-page scene editor reports to (JSON string)."""

    def __init__(self, window):
        super().__init__(window)
        self._window = window

    @Slot(str)
    def report(self, payload: str) -> None:  # noqa: D401 - Qt slot
        handler = getattr(self._window, "_on_scene_editor_report", None)
        if callable(handler):
            handler(payload)


class PreviewSeeker(QObject):
    """Bridges the Qt WebEngine page to the injected MotionForge runtime.

    Seeks are latest-position-wins: while a ``runJavaScript`` seek is in flight
    every further request only replaces the pending timestamp.  The callback of
    the in-flight call checks that its timestamp is still the latest one before
    it is allowed to report completion, so a slow old callback can never confirm
    a stale position (the old "search jumps backwards randomly" bug).

    All calls happen on the GUI thread (``runJavaScript`` is asynchronous and its
    callback returns on the GUI thread), so no locking is required.
    """

    finished = Signal(dict)
    prepared = Signal()             # the page is booted and ready to be edited
    probed = Signal(dict)
    error = Signal(str)
    seek_done = Signal(float, bool)   # seconds, committed (True) or superseded (False)
    seek_settled = Signal(float)      # newest position, page idle

    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view
        self._seek_generation = 0
        self._prepare_generation = 0
        self._preview_generation = 0
        # latest-position-wins state
        self._requested: Optional[float] = None
        self._inflight: Optional[float] = None
        self._pending: Optional[float] = None
        self.seeks_sent = 0
        self.seeks_coalesced = 0
        # Playback diagnostics and one-in-flight render gate.
        self._diag_pending = False                    # a frame request is on the page thread
        self._diag_requested_frame = -1               # newest frame asked for
        self._diag_target = 0.0                       # newest time asked for (seconds)
        self._diag_timeline_frame = -1                # frame published by the Qt clock
        self._diag_js_time = None                     # reported page playhead (s), when available
        self._diag_update_ms = 0.0                    # Qt dispatch -> runJavaScript callback return
        self._diag_visual_frame_label = "request-completed; display unconfirmed"
        self._diag_queue_ms = 0.0                     # reserved; page clock is a different process
        self._diag_js_entry_ms = None
        self._diag_js_return_ms = None
        self._diag_callback_return_delay_ms = None
        self._diag_js_draw_ms = 0.0                   # synchronous page API seek duration
        self._diag_paint_ms = 0.0                     # rAF callback wait; not displayed-pixel ack
        self._diag_painted_ms = 0.0                   # reserved; physical display is not observable here
        self._diag_last_timing = {}
        self._diag_last_request_times = {}
        self._diag_last_callback_wall = 0.0
        self._diag_last_callback_perf = 0.0
        self._diag_last_result_ms_local = 0.0
        self._diag_last_paint_ack = {}
        self._diag_slow_breakdown = None
        self._diag_last_report = 0.0
        self._diag_updates_sent = 0
        self._diag_request_serial = 0
        self._diag_result_count = 0
        self._diag_last_result_ms = 0.0
        self._diag_last_visual_frame = -1
        self._diag_last_painted_frame = -1
        self._diag_latest_requested_ms = 0.0
        self._diag_last_visual_frame_time = None
        self._diag_rAF = {}
        self._diag_playback = False
        self._diag_fps = 60
        self._diag_scale = 1.0
        self._diag_target = 0.0
        self._diag_start = 0.0
        self._diag_last_update_start = 0.0
        self._diag_last_drop_logged = 0.0
        self._diag_enabled = True
        self._diag_worst_raf_gap_ms = 0.0
        self._diag_worst_raf_callback_ms = 0.0
        self._diag_page_response_ms = 0.0
        self._diag_last_error = ""
        self._diag_log_stride = 30
        self._diag_pending_generation = 0
        self._diag_high_watermark = 0
        self._diag_total_duration_ms = 0.0
        self._diag_result_count = 0
        self._diag_batch_count = 0
        self._diag_batch_duration_ms = 0.0
        self._diag_first_request_ms = 0.0
        self._diag_last_request_ms = 0.0
        self._diag_last_result_ms = 0.0
        self._diag_frame_interval_ms = 1000.0 / 60.0
        self._diag_expected_frame = -1
        self._diag_delayed_frames = 0
        self._diag_nonmonotonic = 0
        self._diag_runtime_info = {}
        self._diag_max_request_to_result_ms = 0.0
        self._diag_min_request_to_result_ms = 0.0
        self._diag_latest_request_time = 0.0
        self._diag_last_visual_time = None
        self._diag_page_last_time = None
        self._diag_raf_gaps = []
        self._diag_callback_costs = []
        self._diag_launch_count = 0
        self._diag_timeout_count = 0
        self._diag_generation = 0
        self._diag_last_frame = -1
        self._diag_frames_requested = 0
        self._diag_frames_completed = 0
        self._diag_first_stall_frame = -1
        self._diag_page_thread_status = "unknown"
        self._diag_js_frame_time = 0.0
        self._diag_gui_tick_time = 0.0
        self._diag_browser_reply_time = 0.0
        self._diag_visual_frame_time = 0.0
        self._diag_status = "idle"
        self._diag_last_log = ""
        self._diag_logged_errors = set()
        self._diag_last_js_frame = -1
        self._diag_last_timeline_frame = -1
        self._diag_previous_response = 0.0
        self._diag_last_requested_ms = 0.0
        self._diag_stale_callbacks = 0
        self._diag_stop_reason = ""
        self._diag_uses_visual_loop = False
        self._diag_renders_in_flight = 0
        self._diag_request_serial = 0
        self._diag_last_serial = 0
        self._diag_visual_hash = None
        self._diag_log = log
        self._diag_page_rAF = None
        self._diag_shutdown = False
        self._diag_page_ref = None
        self._diag_gui_timer = None
        self._diag_page_timer = None
        self._diag_handler = None
        self._diag_noise_reduction = True
        self._diag_qt_callback_started = 0.0
        self._diag_last_ui_frame = -1
        self._diag_ui_frame = -1
        self._diag_render_generation = 0
        self._diag_current_project = ""
        self._diag_clock_offset = 0.0
        self._diag_frame_gap = 0.0
        self._diag_last_timeline_time = 0.0
        self._diag_last_page_report = 0.0
        self._diag_project_duration = 0.0
        self._diag_callback_queue_depth = 0
        self._diag_web_view_width = 0
        self._diag_web_view_height = 0
        self._diag_render_surface = {}
        self._diag_last_step_ms = 0.0
        self._diag_js_total_cost_ms = 0.0
        self._diag_js_max_cost_ms = 0.0
        self._diag_log_prefix = "preview-playback"
        self._diag_log_sample = 0
        self._diag_state = "stopped"
        self._diag_start_monotonic = 0.0
        self._diag_previous_tick = 0.0
        self._diag_last_ack_time = 0.0
        self._diag_ack_frame = -1
        self._diag_page_fps = 0.0
        self._diag_gui_fps = 0.0
        self._diag_rAF_fps = 0.0
        self._diag_min_rAF_gap_ms = 0.0
        self._diag_last_frame_age_ms = 0.0
        self._diag_dropped_update_count = 0
        self._diag_seek_active = False
        self._diag_reason = ""
        self._diag_debug_mode = True
        self._diag_extra = {}
        self._diag_inflight_count = 0
        self._diag_queued_count = 0
        self._diag_timer_callback_ms = 0.0
        self._diag_browser_callback_ms = 0.0
        self._diag_error_count = 0
        self._diag_origin = ""
        self._diag_version = 1
        self._diag_changed = False
        self._diag_worker_count = 0
        self._diag_last_warning = 0.0
        self._diag_cancel_count = 0
        self._diag_pending_frame = -1
        self._diag_status_text = ""
        self._diag_frame_trace = []
        self._diag_instrument = True
        self._diag_rAF_serial = 0
        self._diag_last_visible_frame = -1
        self._diag_last_visible_time = 0.0
        self._diag_frame_latency = 0.0
        self._diag_last_frame_cost = 0.0
        self._diag_report_interval = 1.0
        self._diag_timeline_clock = 0.0
        self._diag_sample = 0
        self._diag_log_enabled = True
        self._diag_pause_reported = False
        self._diag_hardware_hint = "unknown"
        self._diag_pending_ack = False
        self._diag_visual_progress = 0
        self._diag_frame_request_ids = set()
        self._diag_recent_frames = []
        self._diag_recent_rAF = []
        self._diag_frame_update_inflight = False
        self._diag_frame_update_generation = 0
        self._diag_playback_page_time = None
        self._diag_page_response_delay_ms = 0.0
        self._diag_frame_display_latency_ms = 0.0
        self._diag_report = {}
        self._diag_last_tick = 0.0
        self._diag_frame_time_ms = 0.0
        self._diag_visual_time_ms = 0.0
        self._diag_source = ""
        self._diag_play_session = 0
        self._diag_log_detail = False
        self._diag_sync_mode = "native"
        self._diag_rAF_timestamp = 0.0
        self._diag_presentation_ms = 0.0
        self._diag_last_callback = None
        self._diag_pending_since = 0.0
        self._diag_skip = 0
        self._diag_stall_ms = 0.0
        self._diag_timer_delay_ms = 0.0
        self._diag_last_play_frame = -1
        self._diag_frame_number = 0
        self._diag_last_report_frame = -1
        self._diag_console_sample = 0
        self._diag_browser_thread_cost_ms = 0.0
        self._diag_page_loop_active = False
        self._diag_seek_commands = 0
        self._diag_play_request_count = 0
        self._diag_last_seek_target = -1.0
        self._diag_last_target_reason = ""
        self._diag_last_visual_frame_cost_ms = 0.0
        self._diag_max_visual_frame_cost_ms = 0.0
        self._diag_mean_visual_frame_cost_ms = 0.0
        self._diag_visual_cost_count = 0
        self._diag_trace_started = 0.0
        self._diag_last_status_emit = 0.0
        self._diag_page_delta = 0.0
        self._diag_thread = "GUI"
        self._diag_raf_count = 0
        self._diag_js_requested_frame = -1
        self._diag_js_visual_frame = -1
        self._diag_timeline_delta = 0.0
        self._diag_page_delta_frame = 0.0
        self._diag_failure = ""
        self._diag_last_playing = False
        self._diag_last_state = ""
        self._diag_log_once = set()
        self._diag_recent_requests = []
        self._diag_recent_acks = []
        self._diag_frame_settle_ms = 0.0
        self._diag_no_reply_since = 0.0
        self._diag_pending_seek_frame = -1
        self._diag_max_seek_queue = 0
        self._diag_frame_clock_ms = 0.0
        self._diag_javascript_ms = 0.0
        self._diag_visual_frame_elapsed_ms = 0.0
        self._diag_last_rendered_frame = -1
        self._diag_target_frame = -1
        self._diag_timeline_position = 0.0
        self._diag_rAF_stall_count = 0
        self._diag_page_updates = 0
        self._diag_inflight_serial = 0
        self._diag_js_query_pending = False
        self._diag_raw_result = None
        self._diag_timing_samples = []
        self._diag_warnings = []
        self._diag_ready = False
        self._diag_pending_readback = False
        self._diag_native_clock = True
        self._diag_js_clock_origin = 0.0
        self._diag_page_stats = {}
        self._diag_timer_stats = {}
        self._diag_gpu_mode = "not-proven"
        self._diag_trace_enabled = True
        self._diag_drop_log_count = 0
        self._diag_request_timeout_ms = 0.0
        self._diag_callback_count = 0
        self._diag_resolution_factor = 1.0
        self._diag_host = "QtWebEngine"
        self._diag_last_visible_tick = 0.0
        self._diag_start_frame = -1
        self._diag_issue = ""
        self._diag_end_frame = -1
        self._diag_render_cost = 0.0
        self._diag_main_thread_stall = 0.0
        self._diag_browser_alive = True
        self._diag_reported_live = False
        self._diag_last_probe = 0.0
        self._diag_last_seek_complete = 0.0
        self._diag_last_js_callback = 0.0
        self._diag_last_frame_sent = -1
        self._diag_last_frame_rendered = -1
        self._diag_last_gui_sample = 0.0
        self._diag_last_perf_time = 0.0
        self._diag_timestamp_shift = 0.0
        self._diag_live_ticks_at_start = 0
        self._diag_live_ticks_last = 0
        self._diag_page_js_time = 0.0
        self._diag_canvas_width = 0
        self._diag_canvas_height = 0
        self._diag_js_frame_ms = 0.0
        self._diag_avg_frame_ms = 0.0
        self._diag_max_frame_ms = 0.0
        self._diag_render_costs = 0.0
        self._diag_render_cost_samples = 0
        self._diag_report_every = 30
        self._diag_error_message = ""
        self._diag_page_generation = 0
        self._diag_render_path = "rAF-native"
        self._diag_activity = 0
        self._diag_page_raf_gap = 0.0
        self._diag_gui_lag_ms = 0.0
        self._diag_page_render_ms = 0.0
        self._diag_fps_target = 0.0
        self._diag_frame_sync_error = 0.0
        self._diag_async_results = 0
        self._diag_last_render_call = 0.0
        self._diag_inconsistent_frames = 0
        self._diag_fallback_count = 0
        self._diag_min_js_cost_ms = 0.0
        self._diag_last_requested_time = 0.0
        self._diag_frame_result = 0.0
        self._diag_report_pending = False
        self._diag_event_log = []
        self._diag_paused_time = 0.0
        self._diag_seek_coalescing = 0
        self._diag_rAF_overhead_ms = 0.0
        self._diag_report_text = ""
        self._diag_current_state = ""
        self._diag_play_session_id = 0
        self._diag_snapshot_count = 0
        self._diag_pixel_read_cost_ms = 0.0
        self._diag_waited = False
        self._diag_reason_code = ""
        self._diag_last_replay = 0.0
        self._diag_slow_frame_limit = 0.0
        self._diag_stale_result_count = 0
        self._diag_throttle_count = 0
        self._diag_inconsistent_callback_count = 0
        self._diag_gui_clock_ref = 0.0
        self._diag_page_clock_ref = 0.0
        self._diag_last_monotonic = 0.0
        self._diag_visibility = ""
        self._diag_canvas_pixel_size = 0
        self._diag_report_key = ""
        self._diag_verbose = False
        self._diag_telemetry = {}
        self._diag_rAF_callback_ms = 0.0
        self._diag_latest_js_result = {}
        self._diag_task_queue_size = 0
        self._diag_runtime_build = ""
        self._diag_prefers_reduced_motion = None
        self._diag_qt_renderer = "unknown"
        self._diag_recreate_count = 0
        self._diag_last_return_code = None
        self._diag_callback_lag_ms = 0.0
        self._diag_last_reported_visual_frame = -1
        self._diag_last_tick_frame = -1
        self._diag_last_drop_frame = -1
        self._diag_last_timeline_ms = 0.0
        self._diag_last_visual_ms = 0.0
        self._diag_elapsed_ms = 0.0
        self._diag_callback_interval_ms = 0.0
        self._diag_wall_delay_ms = 0.0
        self._diag_probes = 0
        self._diag_pipeline = "GUI->JS->canvas"
        self._diag_cpu_gl_hint = "unknown"
        self._diag_rAF_scheduling = "native"
        self._diag_frame_capture = False
        self._diag_preview_surface = True
        self._diag_async_query_duration_ms = 0.0
        self._diag_last_sync_request = 0.0
        self._diag_timer_active = False
        self._diag_last_end = 0.0
        self._diag_poll_count = 0
        self._diag_last_poll = 0.0
        self._diag_callback_url = ""
        self._diag_freeze_reason = ""
        self._diag_interrupted_count = 0
        self._diag_page_input_latency_ms = 0.0
        self._diag_update_queue = 0
        self._diag_target_read = 0.0
        self._diag_seq = 0
        self._diag_last_sync_offset = 0.0
        self._diag_canvas_frames = 0
        self._diag_requested_frames = 0
        self._diag_stale_frame_count = 0
        self._diag_page_frame_number = -1
        self._diag_clock_state = "native"
        self._diag_last_status = ""
        self._diag_runtime_stats = {}
        self._diag_finish_handler = None
        self._diag_looping = False
        self._diag_report_count = 0
        self._diag_observer_count = 0
        self._diag_frame_update_ms = 0.0
        self._diag_observed_rAF_ms = 0.0
        self._diag_time_info = {}
        self._diag_state_lock = False
        self._diag_resync_count = 0
        self._diag_last_page_pause = 0.0
        self._diag_frame_boundary = 0.0
        self._diag_qt_timer_delay = 0.0
        self._diag_last_visual_success = -1
        self._diag_project_api = ""
        self._diag_trace_args = {}
        self._diag_timing_summary = ""
        self._diag_next_update = 0.0
        self._diag_last_async_callback = 0.0
        self._diag_rAF_result = 0.0
        self._diag_render_attempts = 0
        self._diag_visual_confirmation = False
        self._diag_current_time_ms = 0.0
        self._diag_last_request_target = 0.0
        self._diag_render_event_count = 0
        self._diag_report_mode = "diagnostic"
        self._diag_export_separate = True
        self._diag_callback_queue_wait_ms = 0.0
        self._diag_last_render_success = False
        self._diag_browser_timing = 0.0
        self._diag_visual_sync = "unverified"
        self._diag_latest_frame_number = -1
        self._diag_showing = True
        self._diag_first_result = False
        self._diag_frame_advance = 0.0
        self._diag_player_update = 0
        self._diag_time_jump_count = 0
        self._diag_timeline_frame_ms = 0.0
        self._diag_recent_jumps = []
        self._diag_ui_frame_value = 0
        self._diag_end_event_count = 0
        self._diag_frame_nonce = 0
        self._diag_timer_mode = "Qt timer + JS rAF"
        self._diag_render_generation_id = 0
        self._diag_last_playback_tick_duration_ms = 0.0
        self._diag_canvas_res = (0, 0)
        self._diag_page_clock_ms = 0.0
        self._diag_preview_mode = ""
        self._diag_last_good_time = 0.0
        self._diag_frame_ack_delay_ms = 0.0
        self._diag_no_refresh_count = 0
        self._diag_last_rAF_delta = 0.0
        self._diag_current_rAF_rate = 0.0
        self._diag_qt_tick_rate = 0.0
        self._diag_last_play_click = 0.0
        self._diag_is_renderer_frozen = False
        self._diag_last_gui_update = 0.0
        self._diag_frame_sink = "canvas"
        self._diag_main_loop_note = ""
        self._diag_inflight_request_time = 0.0
        self._diag_request_duration_ms = 0.0
        self._diag_js_response_time_ms = 0.0
        self._diag_last_gs_time = 0.0
        self._diag_css_animation_count = 0
        self._diag_last_vsync_time = 0.0
        self._diag_visible_tick_count = 0
        self._diag_frame_wait_ms = 0.0
        self._diag_pending_seek_time_ms = 0.0
        self._diag_app_tick_duration_ms = 0.0
        self._diag_renderer_error = ""
        self._diag_frame_report_interval = 30
        self._diag_last_rAF_gap = 0.0
        self._diag_tracking_enabled = True
        self._diag_frame_seen = -1
        self._diag_pause_calls = 0
        self._diag_play_calls = 0
        self._diag_set_time_calls = 0
        self._diag_js_calls = 0
        self._diag_render_called = False
        self._diag_performance = {}
        self._diag_tick_sent = 0
        self._diag_last_render_elapsed = 0.0
        self._diag_last_canvas_frame = -1
        self._diag_status_rate = 0.0
        self._diag_started = False
        self._diag_awaiting_result = False
        self._diag_frame_update_count = 0
        self._diag_render_fps = 0.0
        self._diag_rAF_latency = 0.0
        self._diag_js_render_ms = 0.0
        self._diag_canvas_draw_ms = 0.0
        self._diag_async_generation = 0
        self._diag_serialization_ms = 0.0
        self._diag_response_gap_ms = 0.0
        self._diag_active_duration = 0.0
        self._diag_current_frame = -1
        self._diag_last_display_frame = -1
        self._diag_rendering = False
        self._diag_timeout = 0.0
        self._diag_default_fps = 60
        self._diag_rAF_max = 0.0
        self._diag_frame_latency_ms = 0.0
        self._diag_target_rate = 0.0
        self._diag_power_mode = "unknown"
        self._diag_applied_gpu_flag = None
        self._diag_stats_received = 0
        self._diag_selected_backend = "unknown"
        self._diag_log_frames = False
        self._diag_mode = "temporary"
        self._diag_status_data = {}
        self._diag_last_message = ""
        self._diag_pending_responses = 0
        self._diag_shared_clock = False
        self._diag_shown_frame = -1
        self._diag_image_frame = -1
        self._diag_last_ui_time = 0.0
        self._diag_canvas_frame_time = 0.0
        self._diag_last_play_timestamp = 0.0
        self._diag_timeout_reason = ""
        self._diag_resolution = ""
        self._diag_device_scale = 1.0
        self._diag_log_every_n = 30
        self._diag_report_logger = None
        self._diag_gpu_info = "not measured"
        self._diag_result_age = 0.0
        self._diag_perf_warning = ""
        self._diag_max_timer_delay_ms = 0.0
        self._diag_time_source = "Python wall clock"
        self._diag_pending_frame_number = -1
        self._diag_next_requested_frame = -1
        self._diag_last_requested = -1.0
        self._diag_inflight_request = False
        self._diag_last_update_frame = -1
        self._diag_frame_counter = 0
        self._diag_frame_timestamp = 0.0
        self._diag_target_timestamp = 0.0
        self._diag_render_completed = 0.0
        self._diag_async_callback = False
        self._diag_report_age = 0.0
        self._diag_gui_timer_interval = 33
        self._diag_page_timer_interval = 16
        self._diag_busy_time = 0.0
        self._diag_last_js_duration = 0.0
        self._diag_pending_result_count = 0
        self._diag_current_session = 0
        self._diag_position_before_seek = 0.0
        self._diag_is_stale = False
        self._diag_last_target = 0.0
        self._diag_concurrent_loops = 0
        self._diag_frame_queue_depth = 0
        self._diag_useful = True
        self._diag_probe_runtime = 0.0
        self._diag_visual_hash_delta = 0.0
        self._diag_reported_frame = -1
        self._diag_send_rate = 0.0
        self._diag_visual_update_sequence = 0
        self._diag_redraw_started = 0.0
        self._diag_last_web_reply = 0.0
        self._diag_page_render_completed = 0.0
        self._diag_pending_latest = 0.0
        self._diag_output_size = (0, 0)
        self._diag_comment = "diagnostics temporary"
        self._diag_renderer_status = "unknown"
        self._diag_last_page_time = 0.0
        self._diag_is_visible = True
        self._diag_qt_context = "unknown"
        self._diag_qt_threading = "GUI"
        self._diag_block_reason = ""
        self._diag_current_js_request = 0
        self._diag_thread_sample = 0
        self._diag_frame_flushes = 0
        self._diag_gui_stall = 0.0
        self._diag_transport_note = "js_entry/js_return/qt_callback; display unconfirmed"
        self._diag_draw_cost_ms = 0.0
        self._diag_display_rate = 0.0
        self._diag_proof = "not yet"
        self._diag_qt_frame_time = 0.0
        self._diag_last_js_time = 0.0
        self._diag_pause_hold_ms = 0.0
        self._diag_project_render_bytes = 0
        self._diag_rAF_reentrant = 0
        self._diag_css_enabled = True
        self._diag_auto_stop = False
        self._diag_ts_precision = 0.1
        self._diag_last_frame_request = 0.0
        self._diag_output_frame = -1
        self._diag_current_result_frame = -1
        self._diag_last_async_result = 0.0
        self._diag_page_available = True
        self._diag_max_callback_lag = 0.0
        self._diag_tick_timeout = 0.0
        self._diag_last_timeline_update = 0.0
        self._diag_total_js_callback = 0.0
        self._diag_slow_update_count = 0
        self._diag_valid = True
        self._diag_debug_line = ""
        self._diag_last_requested_timeline = 0.0
        self._diag_performance_mode = "unknown"
        self._diag_focus = "unknown"
        self._diag_final_time = 0.0
        self._diag_last_seen_frame = -1
        self._diag_production_mode = True
        self._diag_runtime_page_time = 0.0
        self._diag_live_command_count = 0
        self._diag_test = False
        self._diag_tracebuffer = []
        self._diag_init_completed = False
        self._diag_last_success = 0.0
        self._diag_presented_at = 0.0
        self._diag_frame_counter_js = 0
        self._diag_current_ms = 0.0
        self._diag_last_reported_ms = 0.0
        self._diag_diff_frames = 0
        self._diag_blocking_call_count = 0
        self._diag_frame_request_cost = 0.0
        self._diag_request_to_paint_ms = 0.0
        self._diag_script_time_ms = 0.0
        self._diag_timeline_mismatch = 0.0
        self._diag_last_tick_gap = 0.0
        self._diag_metrics = True
        self._diag_max_raf_interval_ms = 0.0
        self._diag_current_raf_gap = 0.0
        self._diag_total_raf_callback_ms = 0.0
        self._diag_page_exec_time_ms = 0.0
        self._diag_timeline_stall_count = 0
        self._diag_preview_stall_count = 0
        self._diag_resync_needed = False
        self._diag_sampling_rate = 1.0
        self._diag_log_queue = 0
        self._diag_callback_pending = 0
        self._diag_page_time_sample_count = 0
        self._diag_frame_acknowledged = -1
        self._diag_async_updates = 0
        self._diag_repeat_seek_count = 0
        self._diag_last_call_start = 0.0
        self._diag_last_call_finish = 0.0
        self._diag_time_elapsed = 0.0
        self._diag_last_call_result = None
        self._diag_benchmark = False
        self._diag_last_tick_start = 0.0
        self._diag_last_tick_end = 0.0
        self._diag_call_timeout_count = 0
        self._diag_state_check = None
        # A commit is reported once the page has been idle for one event-loop turn
        # (consecutive drag seeks collapse into one "settled" notification).
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(40)
        self._settle_timer.timeout.connect(self._report_settled)

    def _page(self):
        return self.view.page() if self.view is not None else None

    def install(self) -> None:
        page = self._page()
        if page is not None:
            page.runJavaScript("window.__mf && window.__mf.version ? 'ok' : 'missing'", 0, self._on_probe_raw)

    def _on_probe_raw(self, result) -> None:
        if result == "missing":
            self.error.emit("MotionForge runtime missing in preview page")

    def probe(self) -> None:
        page = self._page()
        if page is None:
            return
        self._preview_generation += 1
        generation = self._preview_generation
        page.runJavaScript(
            "(() => { const mf = window.__mf; return mf && typeof mf.probe === 'function' "
            "? JSON.stringify(mf.probe()) : null; })()", 0,
            lambda result, expected=generation: self._on_probe(result, expected),
        )

    def _on_probe(self, result, generation=None) -> None:
        if generation is not None and generation != self._preview_generation:
            return
        info = None
        if isinstance(result, str) and result:
            try:
                info = json.loads(result)
            except Exception:
                info = None
        self.probed.emit(info if isinstance(info, dict) else {"error": "runtime unavailable"})

    def prepare(self, duration_ms: Optional[float]) -> None:
        page = self._page()
        if page is None:
            return
        self._prepare_generation += 1
        generation = self._prepare_generation
        opts = json.dumps({"durationMs": duration_ms, "mediaTimeoutMs": 6000})
        page.runJavaScript(
            f"(() => {{ const mf = window.__mf; if (!mf || typeof mf.prepare !== 'function') "
            f"return Promise.reject(new Error('MotionForge runtime is missing prepare')); "
            f"return mf.prepare({opts}); }})().then(r => JSON.stringify(r || {{}}))"
            ".catch(e => JSON.stringify({error: String(e), mode: 'none'}))",
            0,
            lambda result, expected=generation: self._on_finished_json(result, expected),
        )

    # ------------------------------------------------------------------
    # Seeking (latest-position-wins)
    # ------------------------------------------------------------------
    def notify_prepared(self) -> None:
        """Tell the window the page finished booting its animation runtime."""
        self.prepared.emit()

    @property
    def busy(self) -> bool:
        return self._inflight is not None

    def seek(self, ms: float) -> bool:
        """Request ``ms``. Returns True when a seek was dispatched right now."""
        page = self._page()
        timestamp = max(0.0, float(ms))
        self._requested = timestamp
        if page is None:
            return False
        if self._inflight is not None:
            # Coalesce: keep only the newest position.
            if self._pending is not None:
                self.seeks_coalesced += 1
            self._pending = timestamp
            return False
        self._dispatch(timestamp)
        return True

    def _dispatch(self, timestamp: float) -> None:
        page = self._page()
        if page is None:
            return
        self._inflight = timestamp
        self.seeks_sent += 1
        self._seek_generation += 1
        generation = self._seek_generation
        script = (
            "(() => { const mf = window.__mf; "
            "if (!mf || typeof mf.go !== 'function') return 'missing'; "
            f"const result = mf.go({timestamp:.4f}); "
            "return typeof result === 'string' && result.indexOf('error:') === 0 ? result : 'ok'; })()"
        )
        page.runJavaScript(script, 0, lambda result, gen=generation: self._on_seek(result, gen))

    def _on_seek(self, result, generation: int) -> None:
        self._inflight = None
        latest = generation == self._seek_generation
        if result == "missing":
            self._pending = None
            self.error.emit("MotionForge preview runtime or seek method is unavailable")
            return
        if isinstance(result, str) and result.startswith("error:"):
            self._pending = None
            self.error.emit(f"Preview animation seek failed: {result[6:]}")
            return
        self.seek_done.emit(float(self._requested or 0.0), latest)
        if self._pending is not None:
            nxt = self._pending
            self._pending = None
            self._dispatch(nxt)
            return
        self._settle_timer.start()

    def _report_settled(self) -> None:
        """The page is at the newest requested position and no seek is queued."""
        if self._inflight is not None or self._pending is not None:
            return
        if self._requested is not None:
            self.seek_settled.emit(float(self._requested))

    def live(self) -> None:
        page = self._page()
        if page is not None:
            page.runJavaScript("window.__mf && window.__mf.live ? window.__mf.live() : null")

    def pause_clock(self) -> None:
        """Stop the page's own clock (used while the user drags the timeline)."""
        page = self._page()
        if page is not None:
            page.runJavaScript("window.__mf && window.__mf.pauseClock ? window.__mf.pauseClock() : null")

    def seek_live(self, seconds: float) -> None:
        """Seek without stopping playback (page keeps advancing from there)."""
        page = self._page()
        if page is None:
            return
        page.runJavaScript(
            "ms => { try { return window.__mf && window.__mf.seekLive "
            "? window.__mf.seekLive(ms) : 'unsupported'; } catch (e) { return 'error:' + e; } }",
            max(0.0, float(seconds) * 1000.0),
        )

    def restart(self, callback=None) -> None:
        page = self._page()
        if page is None:
            return
        page.runJavaScript(
            "(() => { const mf = window.__mf; if (!mf) return 'missing'; "
            "if (typeof mf.restart === 'function') return mf.restart(); "
            "if (typeof mf.prepare === 'function' && typeof mf.go === 'function') "
            "return mf.prepare({mediaTimeoutMs: 0}).then(() => mf.go(0)); "
            "return 'missing'; })()", callback or (lambda _result: None),
        )

    def play_media(self) -> None:
        page = self._page()
        if page is not None:
            page.runJavaScript("window.__mf ? window.__mf.playMedia() : null")

    def request_preview_frame(self, seconds: float, frame: int, scale: float, callback,
                              request_times=None) -> None:
        """Render one frame synchronously and read back the previous rAF ack.

        Qt's ``runJavaScript`` does not await a returned Promise, so this script
        must stay synchronous: an ``async`` script always yields ``null`` to Qt
        (that is why js_time/js_draw_ms used to be empty/zero).  Frame
        opportunities are therefore acknowledged in the page with
        ``requestFrameAck`` and read back on the next request.  A returned ack is
        an rAF opportunity (before compositor paint), never a displayed pixel.
        """
        page = self._page()
        if page is None:
            callback(None)
            return
        script = (
            "(arg) => {"
            "  const mf = window.__mf; if (!mf) return null; "
            "  const realNow = () => (mf.realNow ? mf.realNow() : performance.now()); "
            "  const jsEntry = realNow(); "
            "  const prevAck = (typeof mf.lastFrameAck === 'function') ? mf.lastFrameAck() : null; "
            "  let scaleMs = 0; const scaleStart = realNow(); "
            "  if (typeof mf.setPreviewScale === 'function') mf.setPreviewScale(arg.scale); "
            "  scaleMs = realNow() - scaleStart; "
            "  if (typeof mf.setExternalClock === 'function') mf.setExternalClock(true); "
            "  const syncStart = realNow(); "
            "  const presented = (typeof mf.present === 'function') ? mf.present(arg.ms) : null; "
            "  if (!presented && typeof mf.go === 'function') mf.go(arg.ms); "
            "  const syncMs = realNow() - syncStart; "
            "  const ackSerial = (typeof mf.requestFrameAck === 'function') ? mf.requestFrameAck(arg.ms) : null; "
            "  const diagnostic = typeof mf.diagnostic === 'function' ? mf.diagnostic() : {}; "
            "  const timing = presented ? presented.timing : null; "
            "  const canvasMs = (timing && typeof timing.projectCanvasMs === 'number') "
            "    ? timing.projectCanvasMs : null; "
            "  if (canvasMs === null && typeof window.__mfLastRenderCostMs === 'number') "
            "    canvasMs = window.__mfLastRenderCostMs; "
            "  return JSON.stringify({frame: arg.frame, actual: arg.seconds, "
            "    jsEntryPerfMs: jsEntry, jsReturnPerfMs: realNow(), scaleMs: scaleMs, "
            "    syncMs: syncMs, presentTiming: timing, canvasMs: canvasMs, "
            "    ackSerial: ackSerial, prevAck: prevAck, "
            "    error: presented ? presented.result : null, diagnostic: diagnostic}); "
            "}"
        )
        args = {"ms": float(seconds) * 1000.0, "seconds": float(seconds),
                "frame": int(frame), "scale": float(scale),
                "requestTimes": request_times or {}}
        def qt_callback(result):
            callback_perf = time.perf_counter() * 1000.0
            callback_wall = time.time() * 1000.0
            self._diag_last_callback_perf = callback_perf
            self._diag_last_callback_wall = callback_wall
            self._on_preview_frame_result(result, callback, callback_perf, callback_wall,
                                          args["requestTimes"])
        page.runJavaScript(f"({script})({json.dumps(args)})", 0, qt_callback)

    def _on_preview_frame_result(self, result, callback, callback_perf=None, callback_wall=None,
                                 request_times=None) -> None:
        try:
            data = json.loads(result) if isinstance(result, str) else None
            if isinstance(data, dict):
                data["qtCallbackPerfMs"] = callback_perf
                data["qtCallbackWallEpochMs"] = callback_wall
                dispatch_epoch = (request_times or {}).get("dispatch_wall_epoch_ms")
                data["callbackReturnWallDelayMs"] = (
                    (callback_wall - dispatch_epoch) if dispatch_epoch is not None else None)
            callback(data)
        except Exception:
            callback(None)

    def set_preview_scale(self, scale: float) -> None:
        """Ask the page to render its canvas at ``scale`` of the authored size."""
        page = self._page()
        if page is None:
            return
        page.runJavaScript(
            "s => { try { return window.__mf && window.__mf.setPreviewScale ? "
            "window.__mf.setPreviewScale(s) : null; } catch (e) { return null; } }",
            max(0.05, float(scale)),
        )

    def _on_finished_json(self, result, generation=None) -> None:
        if generation is not None and generation != self._prepare_generation:
            return
        info = {}
        if isinstance(result, str) and result:
            try:
                info = json.loads(result)
            except Exception:
                info = {}
        self.finished.emit(info)


class MainWindow(QMainWindow):
    def __init__(self, settings: AppSettings):
        super().__init__()
        self.settings = settings
        self.project: Optional[MotionForgeProject] = None
        self.server: Optional[LocalServer] = None
        self.browser = BrowserManager()
        self.browser.channel = settings.chromium_channel
        self.page_ready = False
        self.seeker: Optional[PreviewSeeker] = None
        self.ai_manager = AIManager(settings)
        self.ai_manager.settings = settings
        self.ai_worker: Optional[AIGenerationWorker] = None
        self._ai_last_request = None
        #: AI asset-aware generation: registry of uploaded assets for the
        #: currently open project (persisted in motionforge.json).
        self._asset_registry = None
        #: Repair/Edit engine of the last applied AI modification (for undo).
        self._last_ai_engine = None
        self._repair_worker = None
        #: Auto Motion Graphics background worker (media → scenes → project).
        self.auto_worker = None
        self._timeline_duration_lock = False
        self._scrubbing = False
        self.ffmpeg: FfmpegInfo = detect_ffmpeg(settings.ffmpeg_path, settings.ffprobe_path)
        self.queue = RenderQueue()
        self.worker: Optional[RenderWorker] = None
        self._workers: list = []
        self.export_settings = ExportSettings(
            output_dir=settings.default_output_dir,
            use_nvenc=settings.use_nvenc_when_available,
        )
        self.preview_mode = "none"
        self.preview_duration_src = ""
        self.validations: list = []
        self.play_started_at = 0.0
        self.play_offset = 0.0
        self.playing = False
        self._preparing_preview = False
        self._pending_seek: Optional[float] = None
        self._preview_scale = 55
        self._preview_fit = True
        self._resize_pending = False
        self._preview_fit_pending = False
        self._inspect_dir = settings_dir() / "inspect"
        self._snapshot: Optional[RenderWorker] = None
        # Hardware report is filled in shortly after startup (never blocks the UI).
        self.hardware = None
        self._gpu_verified = False
        self._job_started_at = 0.0
        self._resume_after_scrub = False
        # Adaptive preview: render resolution and playback rate are independent of
        # the export settings.  They only reduce what the preview page paints.
        self._preview_render_scale = 1.0
        self._preview_quality = "Auto"
        self._preview_quality_scale = 0.0    # 0 = Auto (adaptive)
        self._preview_fps = 60
        self._preview_target_fps = 60
        self._preview_frame_cost_ms = 0.0
        self._preview_slow_frames = 0
        self._preview_fast_frames = 0
        self._preview_last_frame_ms = 0.0
        self._preview_play_time = 0.0
        self._preview_play_started = 0.0
        self._preview_wall_started = 0.0
        self._preview_wall_origin = 0.0
        self._preview_last_paint_at = 0.0
        self._preview_last_paint_pos = 0.0
        # Render-mode state (Draft | Balanced | High Quality).  Must exist before
        # _build_ui() wires the inspector combo and before open_export() reads it.
        self.render_mode = governor.normalized(settings.render_mode)
        # Statement: Stop | Play | Pause | End
        self._playback_state = "STOPPED"
        # Editable Scene Objects: live-editing session state.
        self._scene_editor_enabled = True
        self._selected_object_id: Optional[str] = None
        self._scene_document_dirty = False

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1560, 940)
        self.setMinimumSize(920, 600)
        self._build_ui()
        self._build_timers()
        self._build_shortcuts()
        self._update_ffmpeg_status()
        self._update_actions()

        # Hardware probe + preview scaling defaults (deferred: the window shows first).
        QTimer.singleShot(300, self._detect_hardware)
        self._apply_render_mode(settings.render_mode, log=False)
        self.preview.set_preview_mode(settings.preview_zoom_mode, settings.preview_zoom_custom)
        self.inspector.set_preview_scale(self.preview.zoom_mode(), self.preview.custom_zoom())
        self.preview.set_preview_settings(
            settings.preview_output_template, settings.preview_output_width,
            settings.preview_output_height, settings.preview_viewport_preset)
        self.inspector.set_viewport_preset(settings.preview_viewport_preset)
        self.inspector.set_fit_info("Fit keeps the complete output frame visible and centered.")
        self.preview.set_preview_quality(settings.preview_quality)
        self._preview_quality = self.preview.preview_quality()
        self._preview_quality_scale = PREVIEW_QUALITY.get(self._preview_quality, 0.0)
        self._preview_render_scale = self._preview_quality_scale or 1.0
        self.preview.quality_combo.currentIndexChanged.connect(lambda *_: self._schedule_preview_fit())
        self.bottom.resource_monitor_sampler = ResourceSampler(parent=self)
        self.bottom.resource_monitor_sampler.sampled.connect(self.bottom.resource_monitor.apply_sample)
        self.bottom.resource_monitor_sampler.start()

        if self.settings.last_project_dir and Path(self.settings.last_project_dir).is_dir():
            QTimer.singleShot(600, lambda: self.open_project(Path(self.settings.last_project_dir), quiet=True))

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # ONE central widget holds the top bar and the preview.  (An earlier
        # version built the top bar into a widget that was never set as central;
        # it was garbage-collected and 'Render Video' died with it.)
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.top = TopBar()
        self.top_toolbar = QToolBar("Main Toolbar", self)
        self.top_toolbar.setObjectName("MainTopToolbar")
        self.top_toolbar.setMovable(False)
        self.top_toolbar.setFloatable(False)
        self.top_toolbar.setContextMenuPolicy(Qt.PreventContextMenu)
        self.top_toolbar.setFixedHeight(48)
        self.top_toolbar.setContentsMargins(0, 0, 0, 0)
        self.top_toolbar.addWidget(self.top)
        self.addToolBar(Qt.TopToolBarArea, self.top_toolbar)

        # Center vertical workspace splitter: Preview gets top stretch=1 and
        # BottomWorkspace stays compact (~36 px) until expanded or dragged.
        self.center_splitter = QSplitter(Qt.Vertical)
        self.center_splitter.setChildrenCollapsible(False)
        self.center_splitter.setHandleWidth(5)

        self.preview = PreviewPanel()
        self.preview.setContentsMargins(6, 4, 6, 2)
        self.center_splitter.addWidget(self.preview)
        self.preview.preview_panel_resized.connect(self._on_preview_panel_resized)
        self.setCentralWidget(central)

        # -- dockable panels (Project & Assets, Inspector, Control, V&M, AI Motion)
        self.asset_panel = AssetPanel()
        self.asset_panel.setMinimumWidth(210)
        self.inspector = InspectorPanel()
        self.inspector.setMinimumWidth(240)
        from ui.control_panel import ControlPanel

        self.control_panel = ControlPanel()
        self.control_panel.setMinimumWidth(250)
        self.bottom = BottomPanel()
        pages = self.bottom.take_pages()
        self.bottom_widgets = {
            "ai": SingleTabPanel("AI Motion", pages["ai"]),
            "repair": SingleTabPanel("Project Actions", pages["repair"]),
        }
        self.bottom_workspace = BottomWorkspace(pages["scenes"], pages["queue"], pages["logs"])
        self.center_splitter.addWidget(self.bottom_workspace)
        self.center_splitter.setStretchFactor(0, 1)
        self.center_splitter.setStretchFactor(1, 0)
        root.addWidget(self.center_splitter, 1)

        self._bottom_sync_lock = False
        self.bottom_workspace.expanded_changed.connect(self._on_bottom_expanded_changed)
        self.bottom_workspace.tab_changed.connect(self._on_bottom_tab_changed)
        self.center_splitter.splitterMoved.connect(self._on_center_splitter_moved)

        saved_tab = str(getattr(self.settings, "bottom_panel_tab", "scenes") or "scenes")
        saved_expanded = bool(getattr(self.settings, "bottom_panel_expanded", False))
        self.bottom_workspace.select_tab(saved_tab, expand=saved_expanded)
        self._apply_center_splitter_sizes()

        self.docks = install_docks(self, self.settings)
        self.docks.add("assets", "Project & Assets", self.asset_panel, Qt.LeftDockWidgetArea)
        # V&M: dedicated Voiceover / video to motion workspace.
        from ui.voiceover_motion_panel import VoiceoverMotionPanel

        self.voiceover_panel = VoiceoverMotionPanel()
        self.voiceover_panel.setMinimumWidth(300)
        self._wire_voiceover_panel()
        self.docks.add("ai", "AI Motion", self.bottom_widgets["ai"], Qt.RightDockWidgetArea)
        self.docks.add("voiceover", "V&&M", self.voiceover_panel,
                       Qt.RightDockWidgetArea, tab_with="ai")
        self.docks.add("inspector", "Inspector", self.inspector, Qt.RightDockWidgetArea,
                       tab_with="ai")
        self.docks.add("control", "Control Panel", self.control_panel, Qt.RightDockWidgetArea,
                       tab_with="ai")
        self.docks.add("repair", "Project Actions", self.bottom_widgets["repair"],
                       Qt.RightDockWidgetArea, tab_with="ai")
        # The workspace itself is arranged in showEvent (see _arrange_workspace_once):
        # Qt ignores dock sizing until the window has a real geometry.

        # status bar
        status = QStatusBar()
        status.setSizeGripEnabled(False)
        self.status_label = QLabel("Ready")
        self.status_label.setMinimumWidth(80)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.queue_progress = QProgressBar()
        self.queue_progress.setFixedWidth(220)
        self.queue_progress.setRange(0, 1000)
        self.queue_progress.setValue(0)
        self.queue_progress.setFixedHeight(10)
        self.queue_progress.setVisible(False)
        self.queue_summary = QLabel("")
        self.queue_summary.setObjectName("Muted")
        status.addWidget(self.status_label, 1)
        status.addPermanentWidget(self.queue_summary)
        status.addPermanentWidget(self.queue_progress)
        self.setStatusBar(status)
        self._configure_responsive_tabs_and_combos()
        # View menu: show/hide each panel + Restore Default Layout (Ctrl+0).
        self._install_workspace_menu()

        # wiring
        self.top.open_project.connect(lambda: self.choose_project())
        self.top.new_project.connect(self.new_project)
        self.top.save_project.connect(self.save_project)
        self.top.open_recent.connect(self.show_recent_menu)
        self.top.settings_requested.connect(self.open_settings)
        self.top.help_requested.connect(self.show_help)
        self.top.render_requested.connect(self.open_export)

        self.preview.play_toggled.connect(self.set_playing)
        self.preview.restart_requested.connect(self.restart_preview)
        self.preview.seek_requested.connect(self.scrub_to)
        self.preview.inspect_requested.connect(self.render_still)
        self.preview.fullscreen_toggled.connect(self.toggle_fullscreen_preview)
        self.preview.zoom_changed.connect(self.set_preview_zoom)
        self.preview.quality_changed.connect(self.set_preview_quality)
        self.preview.stage_selected.connect(self._stage_selected)
        self.preview.new_project_requested.connect(self.new_project)
        self.preview.open_project_requested.connect(lambda: self.choose_project())
        self.preview.import_media_requested.connect(self._welcome_import_media)
        self.inspector.viewport_changed.connect(self._set_preview_viewport)
        self.preview.display_resized.connect(self._schedule_preview_fit)
        self.preview.output_format_changed.connect(self._set_preview_output_format)
        # The resize signal belongs to the preview panel, not to MainWindow.
        self.preview.preview_panel_resized.connect(self._on_preview_panel_resized)
        self.inspector.project_changed.connect(self._sync_inspector_canvas)
        self.inspector.width_spin.valueChanged.connect(self._on_canvas_resolution_changed)
        self.inspector.height_spin.valueChanged.connect(self._on_canvas_resolution_changed)
        self.inspector.aspect_combo.currentIndexChanged.connect(self._on_canvas_resolution_changed)
        self.inspector.orient_combo.currentIndexChanged.connect(self._on_canvas_resolution_changed)
        # Same rule as the dialogs: a wheel over the app's panels only scrolls.
        for _panel in [self.inspector, self.preview, self.bottom_workspace, *self.bottom_widgets.values()]:
            install_wheel_guard(_panel)

        self.bottom.scrub.connect(self._begin_scrub)
        self.bottom.scrub_finished.connect(self._finish_scrub)
        self.bottom.scrub.connect(lambda *_: self._refresh_bottom_status_strip())
        # Clicking a scene block only *selects* it (the click still seeks to the
        # clicked time); only a double-click jumps to the scene start.
        self.bottom.scene_clicked.connect(self.inspector.select_scene)
        self.bottom.scene_jump.connect(self.goto_scene)
        self.bottom.scene_double_clicked.connect(self.goto_scene)
        self.bottom.render_requested.connect(self.open_export)
        self.bottom.cancel_job.connect(self.cancel_job)
        self.bottom.cancel_all.connect(self.cancel_all)
        self.bottom.clear_finished.connect(self.clear_finished_jobs)
        self.bottom.open_output.connect(self.open_output_path)
        self.bottom.ai_panel.settings_requested.connect(self.open_ai_settings)
        self.bottom.ai_panel.rules_requested.connect(self.open_motion_rules)
        self.bottom.ai_panel.generate_requested.connect(self.start_ai_generation)
        self.bottom.ai_panel.prompt_settings_detected.connect(self._on_ai_prompt_settings_detected)
        self.bottom.ai_panel.generation_settings_changed.connect(self._on_ai_generation_settings_changed)
        self.bottom.ai_panel.progress.cancel_button.clicked.connect(self.cancel_ai_generation)
        self._auto_state = None
        self._last_auto_settings = {}
        self._ai_prompt_last_signature = None
        self._ai_manual_overrides: set[str] = set()
        self.bottom.ai_panel.set_generation_settings(
            aspect_ratio=str(getattr(self.settings, "ai_generation_aspect", "16:9") or "16:9"),
            resolution=str(getattr(self.settings, "ai_generation_resolution", "1080p") or "1080p"),
            fps=int(getattr(self.settings, "ai_generation_fps", 30) or 30),
            duration=float(getattr(self.settings, "ai_generation_duration", 10.0) or 10.0),
            duration_custom=bool(getattr(self.settings, "ai_generation_duration_custom", False)),
            width=int(getattr(self.settings, "ai_generation_custom_width", 1920) or 1920),
            height=int(getattr(self.settings, "ai_generation_custom_height", 1080) or 1080),
            mark_explicit=False,
        )
        # AI asset-aware generation: Assets button beside Generate.
        self.bottom.ai_panel.assets_requested.connect(self.open_assets_dialog)
        # AI Repair Project / AI Edit Project (shared modification engine).
        repair_panel = self.bottom.repair_panel
        repair_panel.scan_requested.connect(self.scan_current_project)
        repair_panel.repair_requested.connect(self.start_ai_repair)
        repair_panel.edit_requested.connect(self.start_ai_edit)
        repair_panel.undo_requested.connect(self.undo_ai_modification)

        self.inspector.project_changed.connect(self.on_project_edited)
        self.inspector.manual_setting_changed.connect(self._on_inspector_manual_setting_changed)
        self.inspector.scene_selected.connect(self.goto_scene)
        self.inspector.quality_changed.connect(lambda q: setattr(self.export_settings, "quality", q))
        self.inspector.preview_scale_changed.connect(self._inspector_preview_scale)
        self.inspector.render_mode_combo.currentIndexChanged.connect(self._inspector_render_mode)
        self.inspector.composition_changed.connect(self._set_composition)
        # Editable Scene Objects: Control Panel edits the live scene document.
        self.control_panel.object_selected.connect(self._on_object_selected)
        self.control_panel.object_property_changed.connect(self._on_object_property_changed)
        self.control_panel.object_delete_requested.connect(self._on_object_delete_requested)
        self.control_panel.object_visibility_toggled.connect(self._on_object_visibility_toggled)
        self.control_panel.background_property_changed.connect(self._on_background_property_changed)
        self.control_panel.export_captions_requested.connect(self._export_project_captions)
        self.asset_panel.files_dropped.connect(self.import_assets)
        self.asset_panel.import_requested.connect(self.import_assets_dialog)
        self.asset_panel.scene_activated.connect(self.goto_scene)
        self.asset_panel.open_folder_requested.connect(self.open_project_folder)
        self.asset_panel.asset_activated.connect(self._asset_activated)

        self.inspector.set_quality(self.export_settings.quality)
        self._update_ai_panel()

    def _init_workspace_layout(self) -> None:
        """Apply the saved layout, or the shipped default."""
        if not self.docks.restore_state():
            self.docks.apply_default_layout()

    def _install_workspace_menu(self) -> None:
        """View menu: one checkable toggle per panel (same menu a dock shows on
        right-click) plus 'Restore Default Layout'."""
        from PySide6.QtGui import QAction

        bar = self.menuBar()
        bar.setNativeMenuBar(False)   # Windows native menus can't host dock toggles
        rules_menu = bar.addMenu("&Rules")
        entry_rules = QAction("Motion Graphics Rules…", self)
        entry_rules.triggered.connect(self.open_motion_rules)
        rules_menu.addAction(entry_rules)
        entry_ai = QAction("AI Settings…", self)
        entry_ai.triggered.connect(self.open_ai_settings)
        rules_menu.addAction(entry_ai)
        help_menu = bar.addMenu("&Help")
        guide_action = QAction("Help Center", self)
        guide_action.triggered.connect(self.show_help)
        help_menu.addAction(guide_action)
        view = bar.addMenu("&View")
        editable_action = QAction("Control Panel", self)
        editable_action.setToolTip("Show the Control Panel (scene objects and their properties)")
        editable_action.setShortcut(QKeySequence("Ctrl+E"))
        editable_action.triggered.connect(self.show_editable_objects)
        view.addAction(editable_action)
        voiceover_action = QAction("V&&M (Voiceover to Motion)", self)
        voiceover_action.setToolTip("V&M — Voiceover / video → editable scene plan → motion graphics")
        voiceover_action.setShortcut(QKeySequence("Ctrl+Shift+V"))
        voiceover_action.triggered.connect(self.show_voiceover_motion)
        view.addAction(voiceover_action)
        view.addSeparator()
        for key in ("assets", "ai", "voiceover", "control", "inspector", "repair"):
            dock = self.docks.get(key)
            if dock is not None:
                view.addAction(dock.toggleViewAction())
        view.addSeparator()
        for tab_key, tab_label in (("scenes", "Scenes Timeline"), ("queue", "Render Queue"), ("logs", "Application Logs")):
            act = QAction(tab_label, self)
            act.triggered.connect(
                lambda _checked=False, k=tab_key: (
                    self.bottom_workspace.setVisible(True),
                    self.bottom_workspace.select_tab(k, expand=True),
                )
            )
            view.addAction(act)
        view.addSeparator()
        reset = QAction("Restore Default Layout", self)
        reset.setShortcut(QKeySequence("Ctrl+0"))
        reset.triggered.connect(self.restore_workspace)
        view.addAction(reset)
        github = QAction("GitHub", self)
        github.triggered.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://github.com/deepakarya2011")))
        bar.addAction(github)
        linkedin = QAction("LinkedIn", self)
        linkedin.triggered.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://www.linkedin.com/in/deepak-arya-860881276/")))
        bar.addAction(linkedin)
        support = QAction("Support", self)
        support.triggered.connect(self.open_support)
        bar.addAction(support)
        credit = QLabel("by Deepak Arya")
        credit.setObjectName("MenuCredit")
        credit.setContentsMargins(12, 0, 14, 0)
        credit.setToolTip("motionaryAI created and maintained by Deepak Arya")
        bar.setCornerWidget(credit, Qt.TopRightCorner)
        self._menu_credit = credit
        self._editable_objects_action = editable_action

    def _configure_responsive_tabs_and_combos(self) -> None:
        """Keep dock tab labels un-clipped and dropdown popups full-width."""
        from PySide6.QtWidgets import QTabBar
        from ui.settings_layout import configure_combobox_popups

        for bar in self.findChildren(QTabBar):
            bar.setElideMode(Qt.ElideNone)
            bar.setUsesScrollButtons(True)
            bar.setExpanding(False)
        configure_combobox_popups(self)
        fit_buttons(self)

    def restore_workspace(self) -> None:
        """Put every panel back in its shipped place and make them all visible."""
        self.docks.apply_default_layout()
        for key in self.docks._docks:
            self.docks._docks[key].setVisible(True)
        if hasattr(self, "bottom_workspace"):
            self.bottom_workspace.setVisible(True)
            self.bottom_workspace.select_tab("scenes", expand=False)
            self._apply_center_splitter_sizes()
        self._configure_responsive_tabs_and_combos()
        self.log_line("Workspace layout restored to default")

    def _apply_center_splitter_sizes(self) -> None:
        if not hasattr(self, "center_splitter") or not hasattr(self, "bottom_workspace"):
            return
        total_h = max(320, self.center_splitter.height() or (self.height() - 90))
        if self.bottom_workspace.is_expanded():
            wanted = int(getattr(self.settings, "bottom_panel_height", BottomWorkspace.DEFAULT_EXPANDED_HEIGHT) or 210)
            wanted = max(140, min(wanted, max(200, int(total_h * 0.55))))
        else:
            wanted = BottomWorkspace.HEADER_HEIGHT
        self._bottom_sync_lock = True
        try:
            self.center_splitter.setSizes([max(180, total_h - wanted), wanted])
        finally:
            self._bottom_sync_lock = False

    def _on_bottom_expanded_changed(self, expanded: bool) -> None:
        if self._bottom_sync_lock:
            return
        self.settings.bottom_panel_expanded = bool(expanded)
        self._apply_center_splitter_sizes()
        self._refresh_bottom_status_strip()

    def _on_bottom_tab_changed(self, tab_key: str) -> None:
        self.settings.bottom_panel_tab = tab_key
        self._refresh_bottom_status_strip()

    def _on_center_splitter_moved(self, _pos: int, _index: int) -> None:
        if self._bottom_sync_lock or not hasattr(self, "center_splitter"):
            return
        sizes = self.center_splitter.sizes()
        if len(sizes) < 2:
            return
        bottom_h = sizes[1]
        if self.bottom_workspace.is_expanded():
            if bottom_h <= BottomWorkspace.HEADER_HEIGHT + 18:
                self.bottom_workspace.set_expanded(False)
            else:
                self.settings.bottom_panel_height = int(bottom_h)
        elif bottom_h > BottomWorkspace.HEADER_HEIGHT + 28:
            self.settings.bottom_panel_height = int(max(160, bottom_h))
            self.bottom_workspace.set_expanded(True)

    def _refresh_bottom_status_strip(self) -> None:
        if not hasattr(self, "bottom_workspace"):
            return
        tl = self.bottom.timeline
        queue_summary = self.bottom.queue_panel.summary.text()
        self.bottom_workspace.set_status_summary(
            f"Timeline {tl.current_time:.2f}s / {tl.duration:.2f}s  ·  {queue_summary}"
        )

    def show_workspace_menu(self) -> None:
        """Context menu for the empty dock area / menubar shortcut."""
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        for key, dock in self.docks._docks.items():
            menu.addAction(dock.toggleViewAction())
        menu.addSeparator()
        menu.addAction("Restore Default Layout", self.restore_workspace)
        menu.exec(self.mapToGlobal(self.rect().topRight()))

    def _build_timers(self) -> None:
        self.play_timer = QTimer(self)
        self.play_timer.setInterval(33)
        self.play_timer.timeout.connect(self._play_tick)

        # Short-lived poll used while playing to follow the page's own clock.
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._poll_page_time)

        # Seek bridge: only one page seek is in flight at a time; a position that
        # arrives while it runs replaces the pending one (latest-position-wins).
        self._seek_coalescer = SeekCoalescer(self._dispatch_seek, min_interval=0.016)

        self.log_timer = QTimer(self)
        self.log_timer.setInterval(150)
        self.log_timer.timeout.connect(self._flush_logs)
        self.log_timer.start()

        # Editable Scene Objects: coalesced save/refresh after object edits.
        self._scene_refresh_timer = QTimer(self)
        self._scene_refresh_timer.setSingleShot(True)
        self._scene_refresh_timer.setInterval(450)
        self._scene_refresh_timer.timeout.connect(self._on_scene_refresh_timer)

    def _build_shortcuts(self) -> None:
        def sc(seq: str, slot):
            shortcut = QShortcut(QKeySequence(seq), self)
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(slot)
            return shortcut

        sc("Ctrl+O", lambda: self.choose_project())
        sc("Ctrl+N", self.new_project)
        sc("Ctrl+S", self.save_project)
        sc("Ctrl+R", self.open_export)
        sc("F1", self.show_help)
        sc("F11", lambda: self.preview.btn_fullscreen.click())
        sc("Esc", lambda: self._exit_fullscreen())
        sc("Space", lambda: self.set_playing(not self.playing))
        sc("Home", self.restart_preview)
        sc("Right", lambda: self.step_frames(1))
        sc("Left", lambda: self.step_frames(-1))
        sc("Shift+Right", lambda: self.step_frames(1, seconds=True))
        sc("Shift+Left", lambda: self.step_frames(-1, seconds=True))

    # ------------------------------------------------------------------
    # Logging bridge
    # ------------------------------------------------------------------
    def _install_log_bridge(self) -> None:
        from utils.logger import GuiLogBridge

        self.gui_log = GuiLogBridge()
        self.gui_log.attach(lambda level, msg: self._queue_log(level, msg))

    def _queue_log(self, level: str, message: str) -> None:
        self.bottom.append_log(level, message)

    def _flush_logs(self) -> None:
        self.bottom.flush_logs()

    def log_line(self, text: str, level: str = "INFO") -> None:
        self.bottom.append_log(level, f"{time.strftime('%H:%M:%S')}  app  {text}")

    # ------------------------------------------------------------------
    # FFmpeg / actions state
    # ------------------------------------------------------------------
    def _update_ffmpeg_status(self) -> None:
        if self.ffmpeg.available:
            verified = self._hw_available()
            hw = verified or "CPU"
            self.top.set_ffmpeg_status(f"FFmpeg {self.ffmpeg.version.split('-')[0]} · {hw}", "ok")
        else:
            self.top.set_ffmpeg_status("FFmpeg not found", "warn")

    # ------------------------------------------------------------------
    # Hardware detection (Part 5) — runs after the window is visible
    # ------------------------------------------------------------------
    def _hw_available(self) -> str:
        """Verified hardware encoder name, or '' when the CPU must encode."""
        try:
            from utils.hardware import cached_hardware

            report = cached_hardware()
            if not self.settings.auto_hardware_encoder:
                return ""
            return report.first_encoder() or ""
        except Exception:
            return ""

    def _detect_hardware(self) -> None:
        """CPU/RAM/GPU/encoders + a one-shot Chromium GPU probe (background)."""
        try:
            from utils import hardware as hw

            report = hw.cached_hardware(ffmpeg=self.ffmpeg.ffmpeg, encoders=list(self.ffmpeg.encoders))
            self.hardware = report
            for line in report.summary_lines():
                self.log_line("HW · " + line)
            for probe in report.probes:
                if probe.listed:
                    self.log_line(f"HW · encoder {probe.name}: {probe.status}"
                                  + (f" — {probe.error}" if probe.error and not probe.verified else ""),
                                  "INFO" if probe.verified else "WARNING")
            self._update_ffmpeg_status()
            self.bottom.resource_monitor.set_encoder(
                report.first_encoder() or "libx264 (CPU)")
            self.bottom.resource_monitor.lbl_gpu.setToolTip(
                " | ".join(g.describe() for g in report.gpus) or "GPU: N/A")
            self.bottom.resource_monitor.lbl_gpu_mem.setToolTip(
                "Dedicated VRAM reported by Windows (N/A when not exposed)")
        except Exception as exc:  # pragma: no cover - never block startup
            self.log_line(f"Hardware detection failed: {exc}", "WARNING")
            return
        # The Chromium probe launches a browser: do it in a worker thread.
        if self.hardware and self.hardware.chromium_gpu_accel is None:
            import threading

            channel = self.settings.chromium_channel

            def _probe() -> None:
                from utils import hardware as hw2

                accel, detail = hw2.chromium_gpu_probe(channel)
                hw2.set_chromium_result(accel, detail)
                QTimer.singleShot(0, lambda: self._on_gpu_probe(accel, detail))

            threading.Thread(target=_probe, name="mf-gpu-probe", daemon=True).start()

    def _on_gpu_probe(self, accel: bool, detail: str) -> None:
        self._gpu_verified = bool(accel)
        self.log_line(f"HW · Chromium GPU acceleration: {'enabled' if accel else 'not available'} ({detail})")

    def _effective_gpu(self) -> bool:
        """Chromium GPU rendering only when the user enabled it *and* it was verified."""
        return bool(self.settings.hardware_accel) and bool(self._gpu_verified)

    def _update_actions(self) -> None:
        has_project = self.project is not None
        self.top.set_render_enabled(has_project)
        action = getattr(self, "_editable_objects_action", None)
        if action is not None:
            action.setEnabled(self._editable_project())
        queue_panel = getattr(getattr(self, "bottom", None), "queue_panel", None)
        if queue_panel is not None:
            queue_panel.btn_render.setEnabled(has_project)

    def _update_project_chips(self) -> None:
        if self.project is None:
            self.top.set_project_status("No project", "neutral")
            return
        control = MODE_DESCRIPTIONS.get(self.preview_mode, self.preview_mode)
        self.top.status_chip.setToolTip(control)
        problems = [v for v in self.validations if v]
        if problems:
            self.top.status_chip.setToolTip(control + "\n\n" + "\n".join(problems))
        kind = "warn" if problems else "ok"
        text = f"{self.project.name} · {self.project.width}×{self.project.height} · {self.project.duration:.2f}s"
        self.top.set_project_status(text, kind)
        self.inspector.set_control_badge(
            {"api": "API", "dom": "DOM", "raf-replay": "REPLAY", "none": "LIVE"}.get(self.preview_mode, "?"),
            "ok" if self.preview_mode in ("api",) else ("ok" if self.preview_mode == "dom" else "warn"),
        )
        short = MODE_DESCRIPTIONS.get(self.preview_mode, self.preview_mode)
        self.inspector.lbl_control.set_value(short)
        self.preview.set_control(short, "ok" if self.preview_mode in ("api", "dom") else "warn")

    # ------------------------------------------------------------------
    # Project lifecycle
    # ------------------------------------------------------------------
    def choose_project(self) -> None:
        start = self.settings.last_project_dir or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Import motion project folder", start)
        if folder:
            self.open_project(Path(folder))

    def open_project(self, root: Path, quiet: bool = False) -> None:
        try:
            project = import_project(root)
        except ProjectImportError as exc:
            log.warning("Import failed: %s", exc)
            if not quiet:
                QMessageBox.warning(self, "Cannot import project", str(exc))
            self.log_line(f"Import failed: {exc}", "ERROR")
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Unexpected import error")
            if not quiet:
                QMessageBox.critical(self, "Import error", f"Unexpected error while importing:\n{exc}")
            return

        # stop playback / tear down preview
        self.set_playing(False)
        self.play_timer.stop()
        self.playing = False
        self.preview.set_playing(False)
        self._playback_state = "STOPPED"
        self.project = project
        project.motion_rules_enabled = bool(getattr(project, "motion_rules_enabled", True))
        # AI asset-aware generation: load this project's uploaded-asset registry.
        from core.ai.asset_registry import AssetRegistry
        self._asset_registry = AssetRegistry(project.root)
        self._asset_registry.load()
        self.settings.motion_rules_enabled = project.motion_rules_enabled
        self._timeline_duration_lock = project.duration_source == "project"
        self._scrubbing = False
        self.preview_mode = "none"
        self.page_ready = False
        self._preparing_preview = True
        self._prepared_once = False
        self._selected_object_id = None
        self._scene_document_dirty = False
        self.control_panel.set_panel_visible(False)

        problem_list = validate_project(project)
        self.validations = problem_list
        missing_refs = any(v.startswith("Missing local references") for v in problem_list)
        self.asset_panel.load_project(project, problem_list)
        if self.server is not None:
            self.server.stop()
        self.server = LocalServer(project.root)
        try:
            self.server.start()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Preview server error", f"Could not start the local preview server:\n{exc}")
            return

        self.export_settings.width = project.width
        self.export_settings.height = project.height
        self.export_settings.fps = project.fps
        self.export_settings.duration = project.duration
        self.export_settings.start_time = 0.0
        self.export_settings.composition = getattr(project, "composition", "fit") or "fit"
        self.export_settings.source_canvas = f"{project.width}x{project.height}"
        if not self.export_settings.output_dir:
            self.export_settings.output_dir = self.settings.default_output_dir or str(Path.home())
        self.export_settings.filename = project.name.replace(" ", "_")

        self.inspector.set_project(project, file_count=len(self.asset_panel.manager.assets),
                                   control_text="detecting…")
        self._sync_control_panel_dock()
        self._sync_inspector_canvas()
        self.inspector.set_viewport_preset(self.settings.preview_viewport_preset)
        self.preview.set_project(project)
        self._apply_preview_scale()
        self.preview.set_status("Loading…", "neutral")
        self.bottom.set_project(project)
        self.bottom.ai_panel.sync_from_project(project)
        self.bottom.ai_panel.set_project(project, self.asset_panel.manager.assets)
        repair_panel = getattr(self.bottom, "repair_panel", None)
        if repair_panel is not None:
            self._last_ai_engine = None
            repair_panel.set_project(project)
            repair_panel.set_undo_available(False)
        self.bottom.set_time(0.0)
        self.play_offset = 0.0
        self._update_actions()
        self._update_project_chips()
        self._refresh_project_caption_availability()
        self.status_label.setText(
            f"Canvas {project.width} × {project.height} · {aspect_ratio.ratio_label(project.width, project.height)} · "
            f"{project.fps} fps · {project.duration:.2f}s")
        self._refresh_bottom_status_strip()

        self.log_line(f"Imported {project.root} (entry={project.entry})")
        for issue in problem_list:
            self.log_line(issue, "WARNING")
        if missing_refs:
            self.preview.set_status("Missing assets", "warn")

        # Load the project inside the embedded Qt WebEngine preview.
        self._attach_web_view()
        self.settings.add_recent(str(project.root))
        self.settings.save()
        self.setWindowTitle(f"{project.name} — {APP_NAME}")
        self.status_label.setText(str(project.root))

    def _attach_web_view(self) -> None:
        """Load the project URL into the embedded Chromium preview."""
        view = self.preview.view
        self.preview.set_stage("preview")
        self.seeker = PreviewSeeker(view, self)
        self.seeker.probed.connect(self._on_probe_result)
        self.seeker.prepared.connect(self._on_scene_prepared)
        self.seeker.finished.connect(self._on_prepare_finished)
        self.seeker.seek_done.connect(self._on_seek_done)
        self.seeker.seek_settled.connect(self._on_seek_settled)
        self.seeker.error.connect(lambda msg: self.log_line(msg, "WARNING"))
        self._seek_coalescer.reset()
        self.page_ready = False
        # The browser viewport follows the responsive preview setting; the
        # project/export canvas dimensions are not changed here.
        quality = PREVIEW_QUALITY.get(self._preview_quality, 0.0)
        self._preview_render_scale = quality or 1.0
        viewport_w, viewport_h = self.inspector.viewport_size()
        # Quality never changes the browser's logical CSS viewport.
        self.browser.set_viewport(max(1, int(round(viewport_w))), max(1, int(round(viewport_h))))
        try:
            view.loadFinished.disconnect(self._on_view_loaded)
        except (RuntimeError, TypeError):
            # Not connected yet: PySide logs a RuntimeWarning instead of raising.
            pass
        view.loadFinished.connect(self._on_view_loaded)
        if self._editable_project():
            # The scene editor reports selection/drag through a web channel; the
            # channel must exist on the page *before* it loads.
            self._register_scene_editor_channel()
        view.setZoomFactor(self._preview_scale / 100.0)
        url = QUrl(self.server.url_for(self.project.entry)) if self.server and self.project else QUrl()
        view.setUrl(url)

    def _set_editable_scene_overlay(self, enabled: bool) -> None:
        '''Keep direct-manipulation outlines on their separate editor layer.'''
        if not self._editable_project() or not self.page_ready:
            return
        self.preview.view.page().runJavaScript(
            "window.MFSceneDoc && window.MFSceneDoc.setEditorOverlay(" +
            ("true" if enabled else "false") + ")")

    def _on_view_loaded(self, ok: bool) -> None:
        self.page_ready = bool(ok)
        if not ok:
            self.preview.set_status("Load error", "warn")
            self.log_line("Preview page failed to load — check the entry HTML file and its assets", "ERROR")
            return
        # Editable Scene Objects: report in-page selection / drag as JSON.
        self._install_scene_editor_client()
        view = self.preview.view
        view.page().setBackgroundColor(Qt.black)
        # Always (re)inject: the runtime must never depend on load order.
        self._inject_runtime()
        self.log_line("Preview page loaded")
        QTimer.singleShot(300, self._apply_preview_scale)
        QTimer.singleShot(320, self._apply_preview_quality)
        QTimer.singleShot(700, self._probe_preview)

    def _inject_runtime(self) -> None:
        from core.animation_controller import RUNTIME_SOURCE
        from core.js import STAGE_SOURCE  # noqa: F401 - import check

        page = self.preview.view.page()
        # Stage helper first: the runtime may use it for the canvas report.
        page.runJavaScript(STAGE_SOURCE)
        page.runJavaScript(
            RUNTIME_SOURCE, self._on_runtime_injected
        )
        # Editable Scene Objects: direct manipulation of the scene in the preview.
        if self.project is not None and getattr(self.project, "editable_scene_objects", False):
            self._install_scene_editor()

    # ------------------------------------------------------------------
    # Editable Scene Objects <-> preview page
    # ------------------------------------------------------------------
    def _editable_project(self) -> bool:
        """True when the open project is an Editable Scene Objects scene.

        Detected from the project metadata *or* the presence of a valid
        ``scene_objects.json`` in the project folder, so an imported folder whose
        ``motionforge.json`` is missing the flag still gets the control panel.
        """
        project = getattr(self, "project", None)
        if project is None:
            return False
        if getattr(project, "editable_scene_objects", False):
            return True
        try:
            return bool(project.scene_doc_path.is_file())
        except (AttributeError, OSError):
            return False

    def _register_scene_editor_channel(self) -> None:
        """Connect the in-page editor overlay's report callback to Qt."""
        page = self.preview.view.page()
        try:
            from PySide6.QtCore import QFile, QIODevice
            from PySide6.QtWebChannel import QWebChannel

            channel = getattr(self, "_scene_channel", None)
            bridge = getattr(self, "_scene_bridge", None)
            if channel is None or bridge is None:
                channel = QWebChannel(page)
                bridge = SceneEditorBridge(self)
                channel.registerObject("mfSceneEditor", bridge)
                self._scene_channel = channel
                self._scene_bridge = bridge
            page.setWebChannel(channel)
            # The client script ships inside Qt's resources; inject it once the
            # page exists so window.QWebChannel is available to the overlay.
            client = getattr(self, "_qwebchannel_client", None)
            if client is None:
                resource = QFile(":/qtwebchannel/qwebchannel.js")
                if resource.open(QIODevice.ReadOnly):
                    client = bytes(resource.readAll()).decode("utf-8")
                    resource.close()
                else:
                    client = ""
                self._qwebchannel_client = client
            if self.page_ready:
                self._install_scene_editor_client()
        except Exception as exc:  # pragma: no cover - Qt version specific
            self.log_line(f"Scene editor channel unavailable: {exc}", "WARNING")

    def _install_scene_editor_client(self) -> None:
        """Inject QWebChannel + the report callback into the loaded page."""
        client = getattr(self, "_qwebchannel_client", "") or ""
        page = self.preview.view.page()
        if not client or page is None:
            return
        page.runJavaScript(client)
        page.runJavaScript(
            "(function(){ if (window.__mfSceneEditorReport) return true; "
            "if (typeof QWebChannel === 'undefined' || !window.qt || "
            "!window.qt.webChannelTransport) return false; "
            "new QWebChannel(window.qt.webChannelTransport, function (channel) { "
            "  var host = channel.objects.mfSceneEditor; "
            "  window.__mfSceneEditorReport = function (payload) { "
            "    if (host && host.report) { host.report(payload); } }; "
            "}); return true; })()")

    def _install_scene_editor(self) -> None:
        from core.js import SCENE_EDITOR_SOURCE

        page = self.preview.view.page()
        page.runJavaScript(SCENE_EDITOR_SOURCE)
        page.runJavaScript("typeof window.__mfSceneEditor === 'object'")
        if self._scene_editor_enabled:
            page.runJavaScript("window.__mfSceneEditor && window.__mfSceneEditor.enable(true)")
        else:
            self._set_editable_scene_overlay(False)
            QTimer.singleShot(250, self._refresh_scene_editing)

    def _refresh_scene_editing(self) -> None:
        """Read the live scene objects and populate the Control Panel."""
        if not self._editable_project() or not self.page_ready or self.seeker is None:
            self.control_panel.set_panel_visible(False)
            return
        scene_index = self._current_scene_index()
        # Full document objects (every property the Control Panel edits) rather
        # than the runtime's summary list: one entry per real scene object.
        script = (
            "(() => { const api = window.MFSceneDoc; "
            "if (!api || typeof api.objects !== 'function') return null; "
            "const doc = api.document(); if (!doc) return null; "
            "const objects = []; "
            "(doc.scenes || []).forEach((s, i) => { "
            "  (function walk(list) { (list || []).forEach(o => { "
            "    objects.push(Object.assign({}, o, {scene: i, "
            "      visible: o.visible !== false, "
            "      animationCount: (o.animation || []).length})); "
            "    if (o.children) walk(o.children); "
            "  });})(s.objects); }); "
            "return JSON.stringify({objects: objects, "
            f"background: api.background({scene_index}), "
            "scenes: doc.scenes.map(s => ({id: s.id, name: s.name, start: s.start, "
            "duration: s.duration}))}); })()"
        )
        self.preview.view.page().runJavaScript(script, 0, self._on_scene_objects_loaded)

    def _on_scene_objects_loaded(self, result) -> None:
        if not self._editable_project():
            return
        try:
            payload = json.loads(result) if isinstance(result, str) and result else None
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            # The runtime is not ready yet: retry briefly instead of showing an
            # empty Control Panel (also covers a page still booting its engine).
            self._scene_load_attempts = getattr(self, "_scene_load_attempts", 0) + 1
            if self._scene_load_attempts <= 8:
                QTimer.singleShot(400, self._refresh_scene_editing)
            else:
                self._scene_load_attempts = 0
                self.control_panel.set_panel_visible(False)
            return
        self._scene_load_attempts = 0
        selected = self._selected_object_id
        self.control_panel.set_scene_objects(payload.get("objects") or [], selected_id=selected,
                                         background=payload.get("background"),
                                         scenes=payload.get("scenes"),
                                         scene_index=self._current_scene_index())
        self.voiceover_panel.set_project_captions_available(
            any(o.get("caption") for o in (payload.get("objects") or []))
        )
        # Make sure the user can actually see the Control Panel: show + raise its
        # dock (it can be a background tab or hidden by a restored workspace layout).
        self._sync_control_panel_dock()
        self._reveal_inspector(select_first=True)

    def _seek_to_scene_of_object(self, object_id: str) -> None:
        """Move the playhead to the scene that owns ``object_id``.

        The object list follows the playhead (only the current scene's objects are
        editable there). Selecting a row from another scene therefore seeks to it,
        so the Inspector always shows - and edits - the scene the user picked
        instead of silently applying the change to whatever scene is playing.
        """
        if object_id in ("", self.control_panel.BACKGROUND_ID):
            return
        index = getattr(self.inspector, "object_scene", {}).get(object_id)
        if index is None or not self.project or not self.project.scenes:
            return
        index = int(index)
        if index == self._current_scene_index() or not (0 <= index < len(self.project.scenes)):
            return
        scene = self.project.scenes[index]
        self.set_playing(False)
        # Land just inside the scene so its objects are the ones being edited.
        self.scrub_to(scene.start + min(0.05, max(0.0, scene.duration / 2)))
        self.inspector.select_scene(index)
        self.bottom.select_scene(index)
        self.log_line(f"Scene '{scene.name}' selected for object editing")
        # Re-read the list for that scene; keep the object the user picked.
        QTimer.singleShot(160, lambda oid=object_id: self._select_after_scene_jump(oid))

    def _select_after_scene_jump(self, object_id: str) -> None:
        self._refresh_scene_editing()
        QTimer.singleShot(120, lambda: self.control_panel.select_object(object_id))

    def _current_scene_index(self) -> int:
        if not self.project or not self.project.scenes:
            return 0
        t = self.preview.current_time
        for index, scene in enumerate(self.project.scenes):
            if scene.start <= t < scene.start + scene.duration:
                return index
        return max(0, len(self.project.scenes) - 1)

    def _on_scene_editor_report(self, payload) -> None:
        """Selection / drag reports from the in-page editor overlay."""
        try:
            data = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        except ValueError:
            return
        kind = data.get("kind")
        if kind == "select":
            self._selected_object_id = data.get("id")
            if self._selected_object_id:
                self.control_panel.select_object(self._selected_object_id)
            else:
                self.control_panel.select_object(self.control_panel.BACKGROUND_ID)
        elif kind == "moved":
            self._selected_object_id = data.get("id")
            self._save_scene_document()
            self._refresh_scene_editing()
        elif kind == "ready":
            if self._scene_editor_enabled:
                self._refresh_scene_editing()
        elif kind == "delete-request" and self._selected_object_id:
            self._on_object_delete_requested(self._selected_object_id)

    def _sync_control_panel_dock(self) -> None:
        """The Control Panel dock is only meaningful for scene-object projects."""
        dock = self.docks.get("control")
        if dock is None:
            return
        if self._editable_project():
            dock.setVisible(True)
        else:
            self.control_panel.object_list.clear()
            dock.setVisible(False)

    def _reveal_inspector(self, select_first: bool = False) -> None:
        """Show, raise and focus the Control Panel dock (the object editor)."""
        if not self._editable_project():
            return
        dock = self.docks.get("control")
        if dock is None:
            return
        if not dock.isVisible():
            dock.setVisible(True)
        # raise_() also brings a tabified dock to the front of its tab group.
        dock.raise_()
        self.docks._schedule_save()
        self.control_panel.reveal_objects()
        # Re-apply once Qt has processed the dock/tab visibility change: the
        # section's offset is only valid after the page has been laid out.
        QTimer.singleShot(0, self.control_panel._content_scroll_to_objects)
        if select_first and self.control_panel.current_object_id() in (None, self.control_panel.BACKGROUND_ID):
            # Start on a real object rather than the background/empty form.
            rows = self.control_panel.object_list.count()
            if rows > 1:
                self.control_panel.object_list.setCurrentRow(1)

    def show_editable_objects(self) -> None:
        """Menu action: open the Control Panel (scene objects and properties)."""
        if not self._editable_project():
            QMessageBox.information(
                self, "Control Panel",
                "This project has no editable scene objects.\n\n"
                "Editable objects are created when motion graphics are generated with "
                "Settings → Editable Scene Objects enabled.")
            return
        if not self.docks.get("control").isVisible():
            self.docks.get("control").setVisible(True)
        self._reveal_inspector()
        # Give the Control Panel the height its form needs.
        QTimer.singleShot(0, self.docks.fit_bottom_docks)
        self._refresh_scene_editing()
        self.log_line("Control Panel opened")

    def _on_object_selected(self, object_id: str) -> None:
        self._selected_object_id = object_id
        if not self._editable_project() or not self.page_ready:
            return
        target = "null" if object_id in ("", self.control_panel.BACKGROUND_ID) else json.dumps(object_id)
        self.preview.view.page().runJavaScript(
            f"window.MFSceneDoc && window.MFSceneDoc.select({target})")
        self._seek_to_scene_of_object(object_id)

    def _on_object_property_changed(self, object_id: str, prop: str, value) -> None:
        if not self._editable_project() or not self.page_ready:
            return
        payload = json.dumps({prop: value})
        self.preview.view.page().runJavaScript(
            f"window.MFSceneDoc && window.MFSceneDoc.updateObject({json.dumps(object_id)}, {payload})")
        if prop in ("text", "name"):
            self._schedule_scene_refresh()

    def _on_object_visibility_toggled(self, object_id: str, visible: bool) -> None:
        if not self._editable_project() or not self.page_ready:
            return
        payload = json.dumps({"visible": bool(visible)})
        self.preview.view.page().runJavaScript(
            f"window.MFSceneDoc && window.MFSceneDoc.updateObject({json.dumps(object_id)}, {payload})")
        self._schedule_scene_refresh()

    def _on_object_delete_requested(self, object_id: str) -> None:
        if not self._editable_project() or not self.page_ready:
            return
        answer = QMessageBox.question(
            self, "Delete scene object",
            "Delete this object from the scene? The scene document is updated; the original "
            "AI version is not modified.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self._selected_object_id = None
        self.preview.view.page().runJavaScript(
            f"window.MFSceneDoc && window.MFSceneDoc.removeObject({json.dumps(object_id)})",
            0, lambda _r: self._on_object_deleted(object_id))

    def _on_object_deleted(self, object_id: str) -> None:
        self.log_line(f"Deleted scene object '{object_id}'")
        self._save_scene_document()
        self._refresh_scene_editing()

    def _on_background_property_changed(self, prop: str, value) -> None:
        if not self._editable_project() or not self.page_ready:
            return
        # Always the scene the background row was loaded from (never "whichever
        # scene the playhead happens to be on" after a cross-scene selection).
        scene_index = self.control_panel.background_scene()
        props = {prop: value}
        if prop == "color":
            # Editing the primary colour switches a gradient to a solid fill and
            # a solid fill to the new colour - one obvious, predictable result.
            props = {"backgroundKind": "solid", "color": value}
        elif prop == "to":
            props = {"backgroundKind": "gradient", "to": value}
        self.preview.view.page().runJavaScript(
            f"window.MFSceneDoc && window.MFSceneDoc.setBackground({scene_index}, "
            f"{json.dumps(props)})")

    def _schedule_scene_refresh(self) -> None:
        self._scene_refresh_timer.start()

    def _on_scene_refresh_timer(self) -> None:
        if not self._editable_project():
            return
        self._save_scene_document()
        self._refresh_scene_editing()

    def _save_scene_document(self) -> None:
        """Persist the live scene document (project save/load keeps edits)."""
        if not self._editable_project() or not self.page_ready or self.project is None:
            return
        page = self.preview.view.page()
        target = str(self.project.scene_doc_path)
        page.runJavaScript(
            "(() => { const api = window.MFSceneDoc; "
            "if (!api || typeof api.document !== 'function') return ''; "
            "const doc = api.document(); return doc ? JSON.stringify(doc) : ''; })()",
            0,
            lambda result, path=target: self._write_scene_document(result, path),
        )

    def _write_scene_document(self, result, path: str) -> None:
        if not isinstance(result, str) or not result:
            return
        try:
            doc = json.loads(result)
        except ValueError:
            self.log_line("Scene document could not be read back for saving", "WARNING")
            return
        if not isinstance(doc, dict) or not doc.get("scenes"):
            return
        try:
            from core.scene_objects import save_document, validate_document

            problems = validate_document(doc)
            if problems:
                self.log_line("Scene document not saved: " + "; ".join(problems[:4]), "WARNING")
                return
            save_document(path, doc)
            self._scene_document_dirty = False
        except OSError as exc:
            self.log_line(f"Could not save the scene document: {exc}", "ERROR")

    def _on_runtime_injected(self, result=None) -> None:
        page = self.preview.view.page()
        page.runJavaScript("window.__mf ? window.__mf.version : null", 0, self._verify_runtime)

    def _verify_runtime(self, version) -> None:
        if version:
            self.log_line(f"MotionForge runtime {version} active in preview")
        else:
            self.log_line("MotionForge runtime could not be installed in the preview page", "ERROR")
        QTimer.singleShot(400, self._probe_preview)

    def _on_scene_prepared(self) -> None:
        """The page booted the scene runtime: enable the editor overlay."""
        if not self._editable_project() or not self.page_ready:
            return
        self.preview.view.page().runJavaScript(
            "window.__mfSceneEditor && window.__mfSceneEditor.enable(true)",
            0, lambda _r: self._refresh_scene_editing())

    def _probe_preview(self) -> None:
        if self.seeker is None:
            return
        self.seeker.probe()

    def _on_probe_result(self, raw: dict) -> None:
        if not self.project:
            return
        error = raw.get("error")
        has_api = bool(raw.get("api"))
        duration_hint = raw.get("durationHint")
        fps_hint = raw.get("fpsHint")
        videos = raw.get("videos") or []
        self.preview_mode = "api" if has_api else ("dom" if videos else "none")
        config_owned = self._timeline_duration_lock or self.project.duration_source == "project"

        changed = False
        if duration_hint and not config_owned:
            if abs(float(duration_hint) - self.project.duration) > 0.05:
                self.project.set_duration(float(duration_hint), "page")
                self._timeline_duration_lock = False
                changed = True
        elif not has_api and videos and not config_owned:
            longest = max(videos)
            if abs(longest - self.project.duration) > 0.05:
                self.project.set_duration(float(longest), "video")
                self._timeline_duration_lock = False
                changed = True
        if fps_hint and self.project.duration_source in ("default", "detected"):
            try:
                fps = int(fps_hint)
            except (TypeError, ValueError):
                fps = 0
            if fps in (24, 25, 30, 50, 60, 120) and not config_owned:
                self.project.fps = fps
                changed = True
        if error:
            self.log_line(f"Probe: {error}", "WARNING")
        if changed:
            self._apply_timing_to_ui()
            self.log_line(f"Detected {self.project.duration:.2f}s @ {self.project.fps}fps "
                          f"({self.project.duration_source})")
        self._update_project_chips()
        self.inspector.set_project(self.project, file_count=len(self.asset_panel.manager.assets),
                                   control_text=MODE_DESCRIPTIONS.get(self.preview_mode, ""))
        if self.seeker is not None:
            self.seeker.prepare(self.project.duration * 1000.0)

    def _on_prepare_finished(self, info: dict) -> None:
        if not self._preparing_preview and getattr(self, "_prepared_once", False):
            return
        self._prepared_once = True
        self._preparing_preview = False
        if not self.project:
            return
        mode = info.get("mode") or self.preview_mode
        if self._editable_project():
            self.seeker.notify_prepared()
        span = info.get("span") or {}
        if mode and mode != self.preview_mode:
            self.preview_mode = mode
        detected = str(span.get("source") or "")
        if detected and "hint" not in detected and not self._timeline_duration_lock and self.project.duration_source in ("detected", "default"):
            secs = float(span.get("max") or 0) / 1000.0
            if secs > 0.5 and abs(secs - self.project.duration) > 0.15:
                self.project.set_duration(secs, f"page-{detected}")
                self._apply_timing_to_ui()
                self.log_line(f"Measured animation length {secs:.2f}s ({detected})")
        self._update_project_chips()
        self.preview.set_status(self.project.name, "ok")
        self.log_line(f"Preview ready · control={self.preview_mode} · duration={self.project.duration:.2f}s")
        if self.inspector.autoplay_check.isChecked():
            self.set_playing(True)
        elif self.seeker is not None:
            pending = self._pending_seek
            self._pending_seek = None
            self.freeze_preview(pending if pending is not None else 0.0)
        self._pending_seek = None
        self._apply_preview_scale()
        self._apply_preview_quality()
        if self._editable_project():
            # The scene document is live: populate the Control Panel.
            QTimer.singleShot(120, self._refresh_scene_editing)

    def _apply_timing_to_ui(self) -> None:
        if not self.project:
            return
        self.preview.set_timing(self.project.duration, self.project.fps)
        self.bottom.set_timing(self.project.duration, self.project.fps)
        self.inspector.set_project(self.project, file_count=len(self.asset_panel.manager.assets),
                                   control_text=MODE_DESCRIPTIONS.get(self.preview_mode, ""))
        self._sync_inspector_canvas()
        self.export_settings.duration = self.project.duration
        if self.export_settings.start_time >= self.project.duration:
            self.export_settings.start_time = 0.0
        # Paint the current playhead on the timeline too (it is the seek surface).
        self.bottom.set_time(self.preview.current_time)
        self._update_project_chips()

    def on_project_edited(self) -> None:
        if not self.project:
            return
        self._timeline_duration_lock = True
        self.project.duration_source = "project"
        self.preview.set_timing(self.project.duration, self.project.fps)
        self.bottom.set_project(self.project)
        self._sync_inspector_canvas()
        self.export_settings.width = self.project.width
        self.export_settings.height = self.project.height
        self.export_settings.fps = self.project.fps
        self.export_settings.duration = self.project.duration
        viewport_w, viewport_h = self.inspector.viewport_size()
        self.browser.set_viewport(max(1, int(viewport_w)), max(1, int(viewport_h)))
        self._update_project_chips()
        # Part 3: the canvas proportions follow the project immediately —
        # viewport (CSS-only projects), runtime stage helper (canvas projects),
        # preview scaling and the status line.
        self._apply_canvas_to_preview()
        self.settings.motion_rules_enabled = bool(getattr(self.project, "motion_rules_enabled", True))
        if self.seeker is not None:
            self.seeker.prepare(self.project.duration * 1000.0)
        self.inspector.set_last_render(self.inspector.lbl_last_render.value.text())

    def _on_preview_panel_resized(self, _position: int) -> None:
        """Preview splitter dragged: refit the output frame to the new width."""
        if getattr(self, "_preview_fit", True):
            self._schedule_preview_fit()

    def _sync_inspector_canvas(self) -> None:
        if not self.project:
            return
        self.inspector.width_spin.blockSignals(True)
        self.inspector.height_spin.blockSignals(True)
        self.inspector.width_spin.setValue(int(self.project.width))
        self.inspector.height_spin.setValue(int(self.project.height))
        self.inspector.width_spin.blockSignals(False)
        self.inspector.height_spin.blockSignals(False)
        self.inspector._sync_orientation()
        self.inspector._update_canvas_ratio()

    def _on_canvas_resolution_changed(self, *_args) -> None:
        if not self.project or self.inspector._loading:
            return
        width, height = self.inspector.width_spin.value(), self.inspector.height_spin.value()
        key = str(self.inspector.aspect_combo.currentData() or aspect_ratio.CUSTOM_KEY)
        if (width, height) == (self.project.width, self.project.height) and key == self.project.aspect_key:
            return
        self.project.set_canvas(width, height, key)
        self.export_settings.width, self.export_settings.height = width, height
        self.export_settings.source_canvas = f"{width}x{height}"
        self.settings.preview_output_width = width
        self.settings.preview_output_height = height
        self.settings.preview_output_template = key
        self.settings.save()
        self._apply_canvas_to_preview()
        if self.seeker is not None:
            self.seeker.prepare(self.project.duration * 1000.0)
        self._schedule_preview_fit()



    def _set_preview_output_format(self, width: int, height: int) -> None:
        """Change preview composition frame without touching project/export."""
        if not self.project:
            return
        self.inspector.width_spin.setValue(int(width))
        self.inspector.height_spin.setValue(int(height))
        self._on_canvas_resolution_changed()

    def _set_preview_viewport(self, preset: str) -> None:
        """Select responsive webpage viewport independent of output frame."""
        self.settings.preview_viewport_preset = str(preset)
        self.settings.save()
        if self.project:
            width, height = self.inspector.viewport_size()
            self.browser.set_viewport(max(1, int(round(width))), max(1, int(round(height))))
            self._apply_canvas_to_preview()
            self._schedule_preview_fit()

    def _apply_canvas_to_preview(self, render_scale: Optional[float] = None) -> None:
        """Apply the preview output frame to the page.

        The logical canvas is the single coordinate system: the Chromium viewport
        is always the output frame size, so percentage/vw/vh/flex layout resolves
        against the real design canvas at every quality level. Preview quality
        changes only the raster the stage is presented at (``__mfStage.set``
        ``renderScale``), never the viewport and never the scene geometry.

        Only the preview composition changes. The project model, its timeline and
        the export settings are never modified here.
        """
        if not self.project:
            return
        w, h = int(self.project.width), int(self.project.height)
        src_w, src_h = self.project.source_size()
        mode = self.project.composition or "fit"
        viewport_w, viewport_h = self.inspector.viewport_size()
        # Responsive viewport and output frame are logical values, never quality-scaled.
        view_w = max(1, int(viewport_w))
        view_h = max(1, int(viewport_h))
        self.browser.set_viewport(view_w, view_h)
        if self.page_ready:
            # Preview matches export: the authored composition is placed inside
            # the canvas (fit never distorts, fill crops the preview viewport,
            # stretch is explicit only).
            js = ("(w, h, o) => { try { "
                  "if (window.__mfStage) { window.__mfStage.set(w, h, o); } "
                  "return true; } catch (e) { return String(e); } }")
            opts = {"sourceWidth": int(src_w), "sourceHeight": int(src_h), "mode": mode,
                    "background": self.project.background or "",
                    "renderScale": 1,
                    "noShrink": True}
            import json as _json

            try:
                self.preview.view.page().runJavaScript(f"({js})({w}, {h}, {_json.dumps(opts)})")
            except Exception:
                pass
        suffix = f" · logical canvas {w}×{h} · viewport {view_w}×{view_h}"
        self.status_label.setText(
            f"Project {self.project.width} × {self.project.height} · {self.project.fps} fps · "
            f"{self.project.duration:.2f}s · composition preview {w} × {h} "
            f"({aspect_ratio.ratio_label(w, h)})"
            + (f" · source {src_w}×{src_h} ({mode})" if (src_w, src_h) != (w, h) else "")
            + suffix)
        self._apply_preview_scale()

    # ------------------------------------------------------------------
    # Preview scaling: Fit / Fill / 100% / custom zoom
    # ------------------------------------------------------------------
    def _apply_preview_scale(self) -> None:
        """Fit the selected output frame into the responsive preview viewport.

        Fit is aspect-preserving contain and independent of quality/render buffers.
        """
        if not self.project:
            return
        view = self.preview.view
        # `view` is the QWebEngineView widget (the display surface). QWebEnginePage
        # has no `view()` accessor in PySide6, so measure the widget directly.
        vw = max(100, view.width())
        vh = max(100, view.height())
        frame_w, frame_h = int(self.project.width), int(self.project.height)
        mode = self.preview.zoom_mode()
        data = self.preview.zoom_combo.currentData()
        if mode == "fill":
            factor = aspect_ratio.fill_scale(frame_w, frame_h, vw, vh)
        elif mode == "custom":
            factor = max(0.05, self.preview.custom_zoom() / 100.0)
        elif isinstance(data, int) and data > 0:
            factor = data / 100.0
        else:  # fit: whole output frame visible, aspect ratio preserved
            factor = min(vw / frame_w, vh / frame_h)
        if mode == "fit":
            factor = min(1.0, factor)
        if self.project is None:
            return
        factor = max(0.05, min(4.0, factor))
        self._preview_scale = int(round(factor * 100))
        self._preview_fit = mode == "fit"
        view.setZoomFactor(factor)

    def set_preview_zoom(self, percent: int) -> None:
        """Zoom signal from the preview transport (0 = mode-driven)."""
        mode = self.preview.zoom_mode()
        self.inspector.set_preview_scale(mode, self.preview.custom_zoom())
        self.settings.preview_zoom_mode = mode
        self.settings.preview_zoom_custom = self.preview.custom_zoom()
        self.settings.save()
        if percent > 0:
            self._preview_scale = int(percent)
            self._preview_fit = False
            self.preview.view.setZoomFactor(max(0.05, min(4.0, percent / 100.0)))
        else:
            self._apply_preview_scale()

    def _inspector_preview_scale(self, mode: str, zoom: int) -> None:
        self.preview.set_preview_mode(mode, zoom)
        self.settings.preview_zoom_mode = mode
        self.settings.preview_zoom_custom = int(zoom)
        self.settings.save()
        self._apply_preview_scale()

    def _schedule_preview_fit(self) -> None:
        if getattr(self, "_preview_fit_pending", False):
            return
        self._preview_fit_pending = True
        QTimer.singleShot(0, self._run_scheduled_preview_fit)

    def _run_scheduled_preview_fit(self) -> None:
        self._preview_fit_pending = False
        if self.project and getattr(self, "_preview_fit", True):
            self._apply_preview_scale()

    # ------------------------------------------------------------------
    # Preview quality: renders the preview at a fraction of the project size.
    # This never touches project files, scene coordinates or export settings.
    # ------------------------------------------------------------------
    def set_preview_quality(self, label: str) -> None:
        if label not in PREVIEW_QUALITY:
            label = PREVIEW_QUALITY_LABELS[0]
        self._preview_quality = label
        self._preview_quality_scale = PREVIEW_QUALITY[label]
        if label != "Auto" and self._preview_quality_scale:
            self.log_line(
                f"Preview quality {label} — preview renders at {int(round(self._preview_quality_scale * 100))}% "
                f"of the project resolution (export unaffected)", "INFO")
        self.settings.preview_quality = label
        try:
            self.settings.save()
        except Exception:
            pass
        # A manual choice restarts the adaptive search from that scale.
        self._preview_render_scale = self._preview_quality_scale or min(1.0, self._preview_render_scale or 1.0)
        self._preview_slow_frames = 0
        self._preview_fast_frames = 0
        self._apply_preview_quality()

    def _preview_quality_factor(self) -> float:
        """Render scale for the preview surface (quality mode; Auto adapts live)."""
        if self._preview_quality == "Auto":
            return max(0.25, min(1.0, self._preview_render_scale or 1.0))
        return self._preview_quality_scale or 1.0

    def _apply_preview_quality(self) -> None:
        """Resize the real preview work surface: Chromium viewport + page canvas.

        Only the preview is affected: the WebEngine viewport, the presented stage
        and, via the runtime, the canvas buffers are rendered at the selected
        fraction of the project resolution.  All layout/coordinates stay authored,
        and the export path never calls this.
        """
        if not self.project:
            return
        scale = self._preview_quality_factor()
        self._preview_render_scale = scale
        # Quality settings do not resize scene geometry or CSS composition.
        if self.page_ready:
            self._apply_canvas_to_preview()
        # Present the same fit zoom: quality must not zoom the preview.
        self._apply_preview_scale()

    def _set_composition(self, mode: str) -> None:
        """Project composition changed in the inspector: apply to preview."""
        if not self.project:
            return
        self.project.composition = mode if mode in ("fit", "fill", "stretch") else "fit"
        self._timeline_duration_lock = True
        self.project.duration_source = "project"
        self.export_settings.composition = self.project.composition
        self._apply_canvas_to_preview()
        if mode == "stretch":
            self.log_line("Composition: stretch — the animation proportions will change", "WARNING")

    def _inspector_render_mode(self) -> None:
        """Render-mode combo changed in the inspector (Draft / Balanced / High Quality)."""
        mode = self.inspector.render_mode_combo.currentData() or "Balanced"
        self._apply_render_mode(mode)

    def _apply_render_mode(self, mode: str, log: bool = True) -> None:
        """Performance mode: preview scale + encode quality. Timing never changes."""
        mode = governor.normalized(mode)
        self.render_mode = mode
        self.settings.render_mode = mode
        self.export_settings.perf_mode = mode
        self.inspector.set_render_mode(mode)
        self.export_settings.quality = self.inspector.quality_combo.currentData() or self.export_settings.quality
        if log:
            self.log_line(f"Render mode: {mode} — {governor.describe(mode)}")

    def save_project(self) -> None:
        if not self.project:
            return
        if self._editable_project():
            # Object edits live in the scene document: persist them with the project.
            self._save_scene_document()
        try:
            path = self.project.save(settings_dir())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Save failed", f"Could not save the project configuration:\n{exc}")
            return
        self.settings.save()
        self.log_line(f"Project saved → {path}")
        self.status_label.setText(f"Saved {path}")

    def new_project(self) -> None:
        dialog = NewProjectDialog(Path(self.settings.last_project_dir or Path.home()).parent
                                  if self.settings.last_project_dir else Path.home(), self)
        if dialog.exec() != NewProjectDialog.Accepted:
            return
        try:
            folder = dialog.create()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Could not create project", str(exc))
            return
        self.log_line(f"Created project {folder}")
        self.open_project(folder)

    def open_demo(self) -> None:
        self.open_project(DEMO_PROJECT_DIR)

    def show_recent_menu(self) -> None:
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        recents = [r for r in self.settings.recent_projects if Path(r).is_dir()]
        if not recents:
            act = menu.addAction("(no recent projects)")
            act.setEnabled(False)
        for r in recents[:12]:
            action = menu.addAction(r)
            action.triggered.connect(lambda _=False, path=r: self.open_project(Path(path)))
        menu.addSeparator()
        demo = menu.addAction("Open bundled demo project")
        demo.triggered.connect(self.open_demo)
        menu.exec(self.top.btn_recent.mapToGlobal(self.top.btn_recent.rect().bottomLeft()))

    def open_project_folder(self) -> None:
        if self.project:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.project.root)))

    # ------------------------------------------------------------------
    # Preview playback
    # ------------------------------------------------------------------
    def set_playing(self, playing: bool) -> None:
        if self.project is None or not self.page_ready:
            self.preview.set_playing(False)
            self.playing = False
            self._poll_timer.stop()
            self._playback_state = "STOPPED"
            return
        self.playing = playing
        self._play_generation = getattr(self, "_play_generation", 0) + 1
        self.preview.set_playing(playing)
        sampler = getattr(self.bottom, "resource_monitor_sampler", None)
        if sampler is not None:
            sampler.set_preview_playback(bool(playing))
        if playing:
            # Start from the project rate; the adapter slows down only if the
            # first measured frames prove the page cannot keep up.
            if not self.play_timer.isActive():
                self._preview_fps = max(1, int(self.project.fps))
                self.play_timer.setInterval(self._preview_period_ms(self._preview_fps))
            # Quality the user selected for the preview surface.  Auto starts from
            # the current scale and adapts while playing.
            if self._preview_quality != "Auto":
                self._preview_render_scale = self._preview_quality_scale or 1.0
            else:
                self._preview_render_scale = min(1.0, self._preview_render_scale or 1.0)
            self._apply_preview_quality()
            # If the previous playback ended, restart from 0 instead of
            # resuming from the end position (which would do nothing).
            if self._playback_state == "ENDED":
                self.play_offset = 0.0
                self.play_started_at = time.time()
                self.preview.update_time(0.0)
                self.bottom.set_time(0.0)
                # Rewind the page itself.  A plain seek(0) does not rewind GSAP
                # (seekGsap(0) intentionally only pauses), so the timeline would
                # stay finished and live()/play() could not replay it.
                self._seek_coalescer.reset()
                if self.seeker is not None:
                    self.seeker.restart()
                self._playback_state = "PLAYING"
            else:
                self.play_offset = self.preview.current_time
                self.play_started_at = time.time()
                self._playback_state = "PLAYING"
            # The playback clock runs in wall-clock time from this position.
            self._preview_play_time = self.play_offset
            self._preview_play_started = time.time()
            self._preview_wall_origin = self.play_offset
            self._preview_wall_started = time.time()
            self._preview_last_paint_at = 0.0
            self._preview_last_paint_pos = self.play_offset
            self._preview_last_frame_ms = 0.0
            self._preview_slow_frames = 0
            self._preview_fast_frames = 0
            if self.seeker is not None:
                # Preview playback is driven exclusively by this Qt clock. Do not
                # start the page's own play() loop: two loops run at different
                # rates and the page loop ignores the seeks we send.
                fps = max(1, int(self.project.fps))
                self.seeker.pause_clock()
                self._request_clocked_preview_frame(self.play_offset, fps)
            self.play_timer.start()
            # During playback the GUI clock (_play_tick) is authoritative.
            # The page-clock poll is intentionally not started here: it would
            # overwrite play_offset with the page's transient time (which may
            # be at 0 or duration when the page's own animation loops), causing
            # the playhead to oscillate between start and end.
        else:
            self.play_timer.stop()
            self._poll_timer.stop()
            if self.seeker is not None:
                # Invalidate any in-flight playback frame: its callback must not
                # clear the gate for the paused frame that follows below.
                self.seeker._diag_pending = False
            # Pausing must land on the position the user last chose (a seek that
            # was committed while playing), not on the wall-clock estimate.
            requested = self._seek_coalescer.last_sent
            if self._seek_coalescer.busy and requested is not None:
                current = requested / 1000.0
            else:
                current = self._current_play_time()
            if self.project is not None:
                current = max(0.0, min(current, self.project.duration))
            if self.seeker is not None:
                self.seeker.pause_clock()
                self.freeze_preview(current)
            self.preview.update_time(current)
            self.bottom.set_time(current)
            # Keep the state machine truthful: pausing at the end leaves the
            # preview at the end (ENDED), so Play restarts from 0 instead of
            # resuming a dead position.
            if current >= float(self.project.duration) - 1e-3:
                self._playback_state = "ENDED"
            else:
                self._playback_state = "PAUSED"
            # A fixed quality is restored for the still preview (Auto keeps the
            # scale it last measured, so subsequent playback starts where it left off).
            self._apply_preview_quality()

    def freeze_preview(self, seconds: float) -> None:
        """Freeze the preview animation at an exact timestamp (latest-wins seek)."""
        if self.seeker is None:
            return
        if self.project is None:
            return
        ms = max(0.0, seconds * 1000.0)
        if self.preview_mode in ("none", "raf-replay"):
            # Replaying a JS loop must start from an exact frame boundary.
            ms = round(ms * self.project.fps / 1000.0) * 1000.0 / self.project.fps
        # Pause the page's own clock before seeking so CSS/GSAP animations
        # cannot advance between the pause request and the seek completing.
        # This keeps the frozen frame exactly at the requested timestamp.
        if self.seeker is not None and self.page_ready:
            self.seeker.pause_clock()
        # Jitter guard: while a seek is still running, a request for (almost) the
        # same position is redundant.  A different position always wins.
        last = self._seek_coalescer.last_sent
        if (self._seek_coalescer.busy and last is not None and abs(last - ms) < 0.05):
            return
        self._seek_coalescer.request(ms)

    def _dispatch_seek(self, ms: float) -> bool:
        """SeekCoalescer sink: hand one (newest) position to the preview page."""
        if self.seeker is None or not self.page_ready:
            # Nothing to seek yet: keep the request, apply it once the page is ready.
            self._pending_seek = ms / 1000.0
            return False
        return bool(self.seeker.seek(ms))

    def _on_seek_done(self, seconds: float, committed: bool) -> None:
        """Seek callback from the page: release the coalescer slot."""
        if self.seeker is None:
            return
        self._seek_coalescer.complete()

    def _on_seek_settled(self, seconds: float) -> None:
        """Page is idle at ``seconds``: sync the clock labels to the exact position."""
        if not self.project or self.playing or self._scrubbing or self.seeker is None:
            return
        if self.seeker._inflight is not None or self.seeker._pending is not None:
            return
        t = max(0.0, min(float(seconds) / 1000.0, self.project.duration))
        self.preview.update_time(t)
        self.bottom.set_time(t)

    # ------------------------------------------------------------------
    def _poll_page_time(self) -> None:
        """Sync UI labels to the page's settled position when not playing.

        During playback this timer is not started, so the GUI clock (_play_tick)
        is authoritative.  The page's transient time (e.g. at loop start/end)
        must never overwrite play_offset or the playhead would oscillate
        between 0 and duration.
        """
        if self.seeker is None or self.project is None or self.playing or self._scrubbing:
            return
        seeker = self.seeker
        play_generation = getattr(self, "_play_generation", 0)
        seek_generation = seeker._seek_generation
        page = seeker._page()
        if page is None:
            return
        # Never poll while a seek owns the timeline: the page clock is transiently
        # at the pre-seek position and would drag the UI back (the old glitch).
        if seeker.busy or self._seek_coalescer.busy:
            return

        def cb(result):
            try:
                t = float(result)
            except (TypeError, ValueError):
                return
            if (seeker is not self.seeker or self.playing or self._scrubbing
                    or play_generation != getattr(self, "_play_generation", 0)
                    or seek_generation != seeker._seek_generation
                    or seeker.busy
                    or not (0 <= t <= self.project.duration + 0.01)):
                return
            # Only sync UI labels to the page's settled position.  Never touch
            # play_offset / play_started_at — the GUI clock owns those.
            self.preview.update_time(t)
            self.bottom.set_time(t)

        page.runJavaScript(
            "(() => { try { const mf = window.MotionForge; "
            "return mf && typeof mf.time === 'function' ? mf.time() : null; } catch (e) { return null; } })()",
            0,
            cb,
        )

    def _current_play_time(self) -> float:
        if self.project is None:
            return 0.0
        if not self.playing:
            return self.preview.current_time
        # Wall-clock playback: the timeline runs at real time so motion keeps its
        # authored speed, and the one-in-flight gate drops frames Chromium cannot
        # paint.  A stall guard keeps the clock from running away if the page
        # genuinely stops producing frames.
        elapsed = time.time() - self._preview_wall_started
        t = self._preview_wall_origin + elapsed
        if self._preview_last_paint_at and (time.time() - self._preview_last_paint_at) > 0.4:
            t = min(t, self._preview_last_paint_pos + 0.05)
        return min(t, self.project.duration)

    def _play_tick(self) -> None:
        if self.project is None:
            return
        t = self._current_play_time()
        if t >= self.project.duration:
            t = self.project.duration
            self.play_timer.stop()
            self.playing = False
            self.preview.set_playing(False)
            self._playback_state = "ENDED"
            if self.seeker is not None:
                self.seeker.pause_clock()
                self.freeze_preview(t)
        self.preview.update_time(t)
        self.bottom.set_time(t)

        # Queue a preview frame only when the page is idle.  Latest-position-wins:
        # the requested frame always comes from the current wall-clock time, so a
        # slow page renders fewer, current frames instead of lagging behind.
        # This timer tick is the ONLY place a playback frame is scheduled: the
        # runJavaScript callback never chains another request (that chaining is
        # what produced thousands of requests per second and the 1.5 s freezes).
        if self.playing and self.seeker is not None:
            fps = max(1, int(self.project.fps))
            self._request_clocked_preview_frame(t, fps)

    def _request_clocked_preview_frame(self, seconds: float, fps: int) -> None:
        seeker = self.seeker
        if seeker is None or not self.playing or seeker._diag_pending:
            return
        # Frame requests are serialized: exactly one frame is in flight, so the
        # page can never queue work faster than it completes.  (A delayed entry
        # therefore shows up as page_queue, not as an unbounded backlog.)
        frame = int(round(seconds * fps))
        seeker._diag_pending = True
        seeker._diag_requested_frame = frame
        seeker._diag_timeline_frame = frame
        seeker._diag_last_update_start = time.monotonic()
        seeker._diag_request_serial += 1
        serial = seeker._diag_request_serial
        dispatch_perf_ms = time.perf_counter() * 1000.0
        dispatch_monotonic = time.monotonic()
        seeker._diag_last_request_times = {
            "serial": serial,
            "dispatch_perf_ms": dispatch_perf_ms,
            "dispatch_wall_epoch_ms": time.time() * 1000.0,
            "requested_seconds": float(seconds),
            "requested_frame": int(frame),
        }
        seeker._diag_updates_sent += 1
        scale = self._preview_render_scale

        def completed(result):
            if seeker is not self.seeker:
                return
            # Qt entry timestamps for this callback (the runJavaScript result
            # arrives on the GUI thread).  These measure scheduling delay, not
            # physical pixels on screen.
            callback_entry_monotonic = time.monotonic()
            gui_lag_ms = (max(0.0, callback_entry_monotonic - seeker._diag_last_result_ms_local)
                          if seeker._diag_last_result_ms_local else 0.0)
            callback_monotonic = time.monotonic()
            callback_wall = time.time() * 1000.0
            round_trip_ms = (callback_monotonic - dispatch_monotonic) * 1000.0
            seeker._diag_pending = False
            seeker._diag_update_ms = round_trip_ms
            seeker._diag_last_result_ms = callback_monotonic
            seeker._diag_last_callback_wall = callback_wall
            seeker._diag_last_callback_perf = time.perf_counter() * 1000.0
            seeker._diag_last_result_ms_local = callback_entry_monotonic
            seeker._diag_result_count += 1
            seeker._diag_last_visual_frame = frame
            seeker._diag_last_painted_frame = -1
            seeker._diag_visual_frame_label = "request-completed; display unconfirmed"
            seeker._diag_gui_stall = gui_lag_ms
            timing = {}
            callback_return_delay = None
            js_internal_ms = None
            page_canvas_ms = None
            prev_ack = None
            if isinstance(result, dict):
                timing = result.get("presentTiming") or {}
                prev_ack = result.get("prevAck") or None
                seeker._diag_last_timing = timing
                seeker._diag_last_paint_ack = prev_ack or {}
                js_entry = result.get("jsEntryPerfMs")
                js_return = result.get("jsReturnPerfMs")
                if js_entry is not None and js_return is not None:
                    js_internal_ms = max(0.0, float(js_return) - float(js_entry))
                page_canvas_ms = result.get("canvasMs")
                seeker._diag_js_entry_ms = js_entry
                seeker._diag_js_return_ms = js_return
                seeker._diag_js_draw_ms = float(timing.get("apiSeekMs") or 0.0)
                callback_return_delay = result.get("callbackReturnWallDelayMs")
                if callback_return_delay is not None:
                    seeker._diag_callback_return_delay_ms = float(callback_return_delay)
                seeker._diag_js_time = js_entry
                if result.get("error"):
                    seeker.error.emit("Preview frame error: " + str(result.get("error")))
            # rAF acknowledgement of the PREVIOUS request (this one just queued
            # its own).  It is a frame opportunity, not a displayed pixel.
            ack_wait_ms = None
            ack_source = "unavailable"
            if isinstance(prev_ack, dict):
                ack_source = str(prev_ack.get("source") or "unknown")
                fired = prev_ack.get("firedPerfMs")
                scheduled = prev_ack.get("scheduledPerfMs")
                if fired is not None and scheduled is not None:
                    ack_wait_ms = max(0.0, float(fired) - float(scheduled))
                seeker._diag_paint_ms = float(ack_wait_ms or 0.0)
            if timing.get("totalMs") is not None:
                seeker._diag_js_draw_ms = float(timing.get("totalMs"))

            if self.playing:
                # Completion is JS return, not physical display paint.
                self._preview_last_paint_at = time.time()
                self._preview_last_paint_pos = self._current_play_time()
            self._preview_frame_measured(round_trip_ms)
            if round_trip_ms >= 250.0:
                seeker._diag_slow_breakdown = {
                    "request": dict(seeker._diag_last_request_times),
                    "qt_return_wall_epoch_ms": callback_wall,
                    "qt_callback_rtt_ms": round_trip_ms,
                    "js_internal_ms": js_internal_ms,
                    "present_timing": timing,
                    "prev_rAF_ack": prev_ack,
                    "gui_gap_ms": gui_lag_ms,
                }

            now = seeker._diag_last_result_ms
            if now - seeker._diag_last_report >= 1.0 or round_trip_ms >= 250.0:
                seeker._diag_last_report = now
                log.info(
                    "[preview-playback] frame=%d requested_s=%.6f qt_callback_rtt_ms=%.1f "
                    "js_ms=%s sync_ms=%.2f api_seek_ms=%.2f canvas_ms=%s "
                    "prev_rAF_wait_ms=%s ack=%s qt_return_delay_ms=%s gui_gap_ms=%.1f "
                    "target_fps=%d scale=%.2f serial=%d%s",
                    frame, float(seconds), round_trip_ms,
                    ("%.2f" % js_internal_ms) if js_internal_ms is not None else "unavailable",
                    float(result.get("syncMs") or 0.0) if isinstance(result, dict) else 0.0,
                    float(timing.get("apiSeekMs") or 0.0),
                    ("%.2f" % float(page_canvas_ms)) if page_canvas_ms is not None else "unavailable",
                    ("%.1f" % ack_wait_ms) if ack_wait_ms is not None else "unavailable",
                    ack_source,
                    ("%.1f" % float(callback_return_delay)) if callback_return_delay is not None else "unavailable",
                    gui_lag_ms,
                    self._preview_fps, self._preview_render_scale, serial,
                    (" slow=" + json.dumps(seeker._diag_slow_breakdown)) if round_trip_ms >= 250.0 else "")
            # Do NOT request the next frame from here. Chaining requests inside the
            # callback used to drive a self-recursive runJavaScript loop: the old
            # async script made Qt return null immediately, the callback fired
            # again, and the log's serial counter advanced ~4700 per second at
            # 60 FPS. That storm blocked the GUI thread for ~1.5 s every ~2.5 s.
            # Only the play clock (_play_tick) schedules frames now, so the rate is
            # bounded by the timer no matter how fast a callback returns.

        seeker.request_preview_frame(seconds, frame, scale, completed,
                                     request_times=dict(seeker._diag_last_request_times))

    def _preview_frame_measured(self, callback_ms: float) -> None:
        """Adaptive preview quality (only when the user chose Auto).

        ``callback_ms`` is the Qt round trip (JS work plus transport), not a
        physical display frame.  Auto only reacts to page-side drawing time:
        a stall caused by the Qt side or by the environment must never drag the
        render scale down (see the 2026-11-24 log where every stall was 0.0 ms of
        page work yet the scale kept being reduced).
        In a fixed quality mode the scale never changes.  Export never reads any
        of these values.
        """
        if self._preview_quality != "Auto":
            return

        draw_ms = 0.0
        if self.seeker is not None:
            draw_ms = float(self.seeker._diag_js_draw_ms or 0.0)
        budget_ms = 1000.0 / max(1, self._preview_fps)

        if draw_ms > budget_ms * 1.2:
            self._preview_slow_frames += 1
            self._preview_fast_frames = 0
        elif draw_ms < budget_ms * 0.6:
            self._preview_fast_frames += 1
            self._preview_slow_frames = 0
        else:
            self._preview_slow_frames = 0
            self._preview_fast_frames = 0

        if self._preview_slow_frames >= 6:
            self._preview_slow_frames = 0
            if self._preview_render_scale > 0.25:
                self._preview_render_scale = max(0.25, self._preview_render_scale * 0.75)
            else:
                return
        elif self._preview_fast_frames >= 60:
            self._preview_fast_frames = 0
            if self._preview_render_scale < 1.0:
                self._preview_render_scale = min(1.0, self._preview_render_scale * 1.25)
            else:
                return
        else:
            return
        # Current scene adapters keep logical geometry and render buffers at
        # output dimensions; Auto records performance without changing composition.
        log.info("[preview-playback] auto preview quality target=%.2f (frame %.1fms)",
                 self._preview_render_scale, callback_ms)

    def _preview_period_ms(self, source_fps: int) -> int:
        """Timer period for the preview clock, never faster than the source rate."""
        return max(8, int(round(1000.0 / max(1, source_fps))))

    def restart_preview(self) -> None:
        if not self.project or not self.page_ready:
            return
        was_playing = self.playing
        self.set_playing(False)
        # Drop the seek issued by the pause path so it cannot land after the
        # restart and drag the page back to the previous position.
        self._seek_coalescer.reset()
        if self.seeker is not None:
            self.seeker.restart()
        self.freeze_preview(0.0)
        self.preview.update_time(0.0)
        self.bottom.set_time(0.0)
        self.play_offset = 0.0
        self.play_started_at = time.time()
        self._play_generation = getattr(self, "_play_generation", 0) + 1
        self._playback_state = "STOPPED"
        if was_playing:
            QTimer.singleShot(0, lambda: self.set_playing(True) if self.page_ready else None)

    def _begin_scrub(self, seconds: float) -> None:
        if not self.project:
            return
        if not self._scrubbing:
            self._resume_after_scrub = self.playing
        self._scrubbing = True
        # The GUI owns the playhead while the user drags: the page clock must not
        # keep advancing it (that is what made drags "snap back").  Playback is
        # paused for the duration of the drag and resumed on release.
        if self.seeker is not None and self.page_ready:
            self.seeker.pause_clock()
        if self.playing:
            self.set_playing(False)
        self.scrub_to(seconds)

    def _finish_scrub(self, seconds: float) -> None:
        if not self.project:
            return
        self.scrub_to(seconds)
        self._scrubbing = False
        self._seek_coalescer.request(min(seconds, self.project.duration) * 1000.0)
        resume = self._resume_after_scrub
        self._resume_after_scrub = False

        def _resume():
            if resume and self.page_ready and not self._scrubbing:
                self.set_playing(True)

        if resume:
            QTimer.singleShot(0, _resume)

    def scrub_to(self, seconds: float) -> None:
        """Move the playhead. UI + clock update synchronously, the page follows."""
        if not self.project:
            return
        fps = max(1, int(self.project.fps))
        duration = float(self.project.duration)
        # Snap to a frame boundary exactly (frame_index / fps) so the same pixel
        # always maps to the same, reportable frame number.  Total frames is
        # round(duration*fps); clamping the *frame* keeps the end reachable and
        # keeps every timestamp a real frame time (clamping seconds first would
        # shift the last frame of e.g. a 2.5s project).
        total_frames = max(1, int(round(duration * fps)))
        frame = int(round(max(0.0, float(seconds)) * fps))
        frame = min(max(0, frame), total_frames - 1)
        seconds = min(frame / float(fps), duration)
        self.preview.update_time(seconds)
        self.bottom.set_time(seconds)
        if not self.page_ready:
            # Remember the position; _on_prepare_finished applies it.
            self._pending_seek = seconds
            return
        if self.playing:
            # Seeking while playing: re-anchor the clock only. Rendering is left to
            # _request_clocked_preview_frame on the next tick so at most one frame
            # (the newest position) is ever in flight; rendering here as well used
            # to stack frames on top of each other during drags.
            self.play_offset = seconds
            self.play_started_at = time.time()
            self._preview_play_time = seconds
            self._preview_play_started = time.time()
            self._preview_wall_origin = seconds
            self._preview_wall_started = time.time()
            self._preview_last_paint_at = 0.0
            self._preview_last_paint_pos = seconds
        else:
            self.freeze_preview(seconds)
        self.preview.set_status(self.project.name, "neutral")

    def step_frames(self, direction: int, seconds: bool = False) -> None:
        if not self.project:
            return
        if self.playing:
            self.set_playing(False)
        step = 1.0 if seconds else 1.0 / self.project.fps
        self.scrub_to(self.preview.current_time + direction * step)

    def goto_scene(self, index: int) -> None:
        if not self.project or index < 0 or index >= len(self.project.scenes):
            return
        scene = self.project.scenes[index]
        self.inspector.select_scene(index)
        if self.play_timer.isActive():
            self.set_playing(False)
        self.set_playing(False)
        self.scrub_to(scene.start)
        self.bottom.select_scene(index)
        self.log_line(f"Jumped to scene '{scene.name}' @ {scene.start:.2f}s")

    def toggle_fullscreen_preview(self, enabled: bool) -> None:
        if enabled:
            self._normal_geometry = self.saveGeometry()
            # Remember which docks were visible so hidden-by-choice panels stay
            # hidden after leaving fullscreen.
            self._dock_visibility = {k: d.isVisible() for k, d in self.docks._docks.items()}
            for dock in self.docks._docks.values():
                dock.setVisible(False)
            if hasattr(self, "bottom_workspace"):
                self._bottom_was_visible = self.bottom_workspace.isVisible()
                self.bottom_workspace.setVisible(False)
            self.top.setVisible(False)
            if hasattr(self, "top_toolbar"):
                self.top_toolbar.setVisible(False)
            self.menuBar().setVisible(False)
            self.preview.btn_fullscreen.setChecked(True)
            self.showFullScreen()
        else:
            self._exit_fullscreen()

    def _exit_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            if hasattr(self, "_normal_geometry"):
                self.restoreGeometry(self._normal_geometry)
            self.top.setVisible(True)
            if hasattr(self, "top_toolbar"):
                self.top_toolbar.setVisible(True)
            self.menuBar().setVisible(True)
            saved = getattr(self, "_dock_visibility", {})
            for key, dock in self.docks._docks.items():
                dock.setVisible(saved.get(key, True))
            if hasattr(self, "bottom_workspace"):
                self.bottom_workspace.setVisible(getattr(self, "_bottom_was_visible", True))
            self.preview.btn_fullscreen.setChecked(False)
        elif hasattr(self, "bottom_workspace") and not self.bottom_workspace.isVisible():
            self.bottom_workspace.setVisible(True)
        self._apply_preview_scale()

    def showEvent(self, event):  # noqa: N802 - Qt API
        super().showEvent(event)
        # The workspace sizes need a real window geometry, which only exists on
        # the first show; arranging earlier silently leaves the docks at their
        # minimum widths.
        self._configure_responsive_tabs_and_combos()
        if not getattr(self, "_workspace_arranged", False):
            self._workspace_arranged = True
            QTimer.singleShot(0, self._arrange_workspace_once)

    def _arrange_workspace_once(self) -> None:
        self._init_workspace_layout()
        self._apply_center_splitter_sizes()
        self._configure_responsive_tabs_and_combos()
        self._refresh_bottom_status_strip()

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        # Fit / Fill follow the view size; fixed zooms don't need to.
        if not hasattr(self, "preview") or self._resize_pending:
            return
        self._resize_pending = True
        QTimer.singleShot(60, self._resize_scale)

    def _resize_scale(self) -> None:
        self._resize_pending = False
        if self.project and getattr(self, "_preview_fit", False):
            self._apply_preview_scale()

    def _stage_selected(self, stage: str) -> None:
        """Returning to the Live stage resumes playback if the project is ready."""
        if stage == "preview" and self.page_ready and not self._preparing_preview:
            if self.inspector.autoplay_check.isChecked() and not self.playing:
                self.set_playing(True)

    # ------------------------------------------------------------------
    # Still capture (Inspect)
    # ------------------------------------------------------------------
    def render_still(self) -> None:
        if not self.project:
            QMessageBox.information(self, "Inspect", "Load a project first.")
            return
        if not self.page_ready:
            self.log_line("Preview is not loaded yet — cannot inspect a frame", "WARNING")
            return
        self.preview.set_stage("preview")
        self.preview.set_status("Capturing frame…", "neutral")
        t = self.preview.current_time
        self.preview.view.page().runJavaScript(
            f"(window.__mf ? window.__mf.go({t * 1000.0:.4f}) : 'missing')"
        )
        # Wait one compositor frame, then grab the widget (WYSIWYG still).
        QTimer.singleShot(260, lambda: self._grab_preview(t))

    def _grab_preview(self, t: float) -> None:
        try:
            from PySide6.QtGui import QPixmap

            self._inspect_dir.mkdir(parents=True, exist_ok=True)
            path = self._inspect_dir / f"still_{int(t * 1000):08d}.png"
            pix: QPixmap = self.preview.view.grab()
            if pix.isNull():
                self.log_line("Still capture failed (empty image)", "ERROR")
                return
            pix.save(str(path), "PNG")
            frame = int(round(t * self.project.fps))
            caption = (f"{path}\n{self.project.width}Ã—{self.project.height} · {t:.3f}s · frame {frame} · "
                       f"preview still (exact frames require a render)")
            self.preview.show_inspect_image(path, caption)
            self.preview.set_status(self.project.name, "neutral")
            self.log_line(f"Inspected frame @ {t:.3f}s → {path}")
        except Exception as exc:  # noqa: BLE001
            self.log_line(f"Still capture error: {exc}", "ERROR")

    # ------------------------------------------------------------------
    # Assets
    # ------------------------------------------------------------------
    def _welcome_import_media(self) -> None:
        """Handle 'Import Media' from the Preview empty state."""
        if self.project is not None:
            self.import_assets_dialog()
            return
        from config.settings import SUPPORTED_AUDIO_EXTENSIONS, SUPPORTED_VIDEO_EXTENSIONS

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import video or voiceover media",
            str(Path.home()),
            "Media (*.mp4 *.mov *.mkv *.webm *.m4v *.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus);;All files (*)",
        )
        if not path:
            return
        ext = Path(path).suffix.lower()
        if ext in SUPPORTED_VIDEO_EXTENSIONS:
            self.voiceover_panel.set_media(video=path)
            self.show_voiceover_motion()
        elif ext in SUPPORTED_AUDIO_EXTENSIONS:
            self.voiceover_panel.set_media(voiceover=path)
            self.show_voiceover_motion()
        else:
            self.new_project()
            if self.project is not None:
                self.import_assets([path])

    def import_assets_dialog(self) -> None:
        if not self.project:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self, "Import assets into project",
            str(Path.home()),
            "Media (*.png *.jpg *.jpeg *.gif *.webp *.svg *.mp4 *.webm *.mov *.mp3 *.wav *.ogg *.woff *.woff2 *.ttf *.otf);;All files (*)",
        )
        if files:
            self.import_assets(files)

    def import_assets(self, files: list) -> None:
        if not self.project:
            return
        try:
            imported = self.asset_panel.manager.import_files(files)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Import failed", str(exc))
            return
        self.asset_panel.refresh_assets()
        self.inspector.set_project(self.project, file_count=len(self.asset_panel.manager.assets))
        self.bottom.ai_panel.set_project(self.project, self.asset_panel.manager.assets)
        self.log_line(f"Imported {len(imported)} asset(s): " + ", ".join(p.name for p in imported))

    def _asset_activated(self, asset: AssetItem) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(asset.path)))

    # ------------------------------------------------------------------
    # AI assistant / provider settings
    # ------------------------------------------------------------------
    def _update_ai_panel(self) -> None:
        panel = self.bottom.ai_panel
        panel.set_provider(self.settings.ai_provider, self.settings.ai_model)
        panel.set_project(self.project, self.asset_panel.manager.assets if self.project else [])
        repair_panel = getattr(self.bottom, "repair_panel", None)
        if repair_panel is not None:
            repair_panel.set_project(self.project)
            repair_panel.set_undo_available(bool(self._last_ai_engine))
        # Editable Scene Objects is a separate setting: show its state next to the
        # rules state the panel already reports.
        panel.set_editable_objects(bool(getattr(self.settings, "editable_scene_objects_enabled", False)))

    def open_ai_settings(self) -> None:
        dialog = AISettingsDialog(self.settings, self)
        install_wheel_guard(dialog)
        if dialog.exec() == AISettingsDialog.Accepted:
            self.ai_manager.reload_custom(self.settings)
            self.settings.save()
            self._update_ai_panel()
            self._refresh_voiceover_generation_readiness()
            self.log_line(f"AI settings saved · {self.settings.ai_provider} · {self.settings.ai_model}")
        else:
            # The dialog mutates the shared AppSettings object; discard the session.
            fresh = AppSettings.load()
            for name in ("ai_provider", "ai_model", "ai_models", "ai_base_url", "custom_providers",
                         "custom_provider_default", "use_custom_provider", "ai_streaming",
                         "ai_configurations", "ai_default_configuration_id",
                         "ai_active_configuration_id", "ai_active_credential_ref",
                         "ai_effort", "task_providers", "whisper"):
                setattr(self.settings, name, getattr(fresh, name))
            self.ai_manager.reload_custom(self.settings)
            self._update_ai_panel()
            self._refresh_voiceover_generation_readiness()

    def _resolve_ai_target(self):
        '''Pick the provider/model/key for a generation, custom providers included.

        Returns (None, None, None) when the settings dialog was opened because
        nothing is configured.
        '''
        label = self.settings.ai_provider or "Gemini"
        custom = self.ai_manager.custom.get_by_label(label)
        if custom is None and self.settings.use_custom_provider and self.ai_manager.custom.default_config():
            custom = self.ai_manager.custom.default_config()
        if custom is not None:
            dialog = self.ai_manager.custom
            key = dialog.get_api_key(custom.uid)
            if not key:
                QMessageBox.information(
                    self, "AI Settings",
                    f"Save an API key for the custom provider '{custom.name}' in AI Settings before generating.")
                self.open_ai_settings()
                return None, None, None
            return custom.display_name(), custom.model, key
        provider = label if label in AIManager.providers else "Gemini"
        model = self.settings.ai_model or DEFAULT_MODELS[provider]
        cred_ref = getattr(self.settings, "ai_active_credential_ref", "")
        api_key = AIManager.get_api_key(cred_ref) if isinstance(cred_ref, str) and cred_ref.strip() else ""
        if not api_key:
            api_key = AIManager.get_api_key(provider)
        if not api_key:
            QMessageBox.information(self, "AI Settings", f"Save a {provider} API key in AI Settings before generating.")
            self.open_ai_settings()
            return None, None, None
        return provider, model, api_key

    # ------------------------------------------------------------------
    # Voiceover to Motion: dedicated workspace pipeline
    # ------------------------------------------------------------------
    def show_voiceover_motion(self) -> None:
        dock = self.docks.get("voiceover")
        if dock is None:
            return
        if not dock.isVisible():
            dock.setVisible(True)
        dock.raise_()
        self.voiceover_panel.restore({
            "options": self.settings.vo2m_options or {},
            "caption_design": self.settings.vo2m_caption_preset,
            "output_dir": self.settings.vo2m_output_dir,
        })
        self._refresh_voiceover_generation_readiness()

    def _wire_voiceover_panel(self) -> None:
        panel = self.voiceover_panel
        panel.media_changed.connect(self._vo2m_media_changed)
        panel.generate_requested.connect(self.start_voiceover_generation)
        panel.cancel_requested.connect(self.cancel_voiceover)
        panel.retry_requested.connect(self.retry_voiceover)
        panel.settings_requested.connect(self.open_ai_settings)
        panel.assets_requested.connect(self.open_assets_dialog)
        panel.transcript_corrected.connect(self._vo2m_apply_corrections)
        panel.plan_table.edited.connect(self._vo2m_on_plan_table_edited)
        panel.export_captions_requested.connect(self._vo2m_export_captions)
        panel.options_changed.connect(self._vo2m_options_changed)
        panel.open_output_requested.connect(self.open_output_path)
        panel.preview_requested.connect(self._vo2m_show_preview)
        panel.render_video_requested.connect(self.open_export)
        self.vo2m_worker = None
        self._vo2m_state: Dict = {}
        self._vo2m_media_error: str = ""
        self._refresh_voiceover_generation_readiness()

    def _voiceover_prerequisite_status(self) -> tuple[bool, bool, str, str]:
        """Inspect Local Whisper and Global AI readiness without mutating UI."""
        from core.ai.local_whisper_provider import WhisperSettings, detect_status, model_status
        from core.ai_manager import AIManager, DEFAULT_MODELS

        whisper = WhisperSettings.from_dict(getattr(self.settings, "whisper", None) or {})
        status = detect_status(whisper, getattr(self.ffmpeg, "ffmpeg", ""))
        whisper_ready = bool(whisper.enabled and status.package_installed and
                             model_status(whisper).get("downloaded"))
        provider = str(getattr(self.settings, "ai_provider", "") or "")
        model = str(getattr(self.settings, "ai_model", "") or "")
        custom = self.ai_manager.custom.default_config() if getattr(
            self.settings, "use_custom_provider", False) else None
        if custom is not None:
            provider, model = custom.display_name(), custom.model
            key_ready = bool(self.ai_manager.custom.get_api_key(custom.uid))
            vision_ready = bool(custom.supports_images)
        else:
            custom = self.ai_manager.custom.get_by_label(provider)
            if custom is not None:
                provider, model = custom.display_name(), model or custom.model
                key_ready = bool(self.ai_manager.custom.get_api_key(custom.uid))
                vision_ready = bool(custom.supports_images)
            else:
                supported = provider in AIManager.providers
                model = model or DEFAULT_MODELS.get(provider, "")
                key_ready = bool(supported and AIManager.get_api_key(provider))
                vision_ready = bool(supported and self.ai_manager.supports_images(provider))
        if not whisper_ready:
            reason = "Local Whisper is not ready. Open Global AI Settings → Whisper to configure it."
        elif not key_ready or not model:
            reason = "Global AI provider/model or credentials are missing. Open Global AI Settings."
        else:
            reason = ""
        tooltip = (
            reason
            or f"Global AI: {provider} · {model}; video analysis "
            + ("uses this provider" if vision_ready else "uses local FFmpeg/OpenCV only")
            + "; speech always uses Local Whisper"
        )
        return whisper_ready, (key_ready and bool(provider and model)), reason, tooltip

    def _refresh_voiceover_generation_readiness(self) -> None:
        whisper_ready, ai_ready, reason, tooltip = self._voiceover_prerequisite_status()
        media_error = getattr(self, "_vo2m_media_error", "")
        if media_error:
            self.voiceover_panel.set_generation_ready(False, media_error)
        else:
            # Keep Generate clickable as soon as valid video media is uploaded;
            # missing AI/Whisper settings are surfaced clearly on click as well.
            self.voiceover_panel.set_generation_ready(True, reason)
        self.voiceover_panel.ai_settings_button.setToolTip(tooltip)
        if not self.voiceover_panel.output_folder():
            fallback_dir = (
                getattr(self.settings, "vo2m_output_dir", "")
                or getattr(self.settings, "default_output_dir", "")
            )
            if fallback_dir and Path(fallback_dir).is_dir():
                self.voiceover_panel.set_output_folder(fallback_dir)


    def _refresh_project_caption_availability(self) -> None:
        has_project_captions = False
        if self.project is not None and self.project.scene_doc_path.is_file():
            try:
                from core.caption_export import caption_export_available  # noqa: PLC0415
                from core.scene_objects import load_document  # noqa: PLC0415

                has_project_captions = caption_export_available(
                    load_document(self.project.scene_doc_path)
                )
            except Exception:  # noqa: BLE001
                has_project_captions = False
        self.voiceover_panel.set_project_captions_available(has_project_captions)
        if has_project_captions:
            self.control_panel.export_captions_btn.setEnabled(True)

    def _vo2m_on_plan_table_edited(self, _edits: dict) -> None:
        if isinstance(self._vo2m_state, dict):
            self._vo2m_state["plan_rows"] = self.voiceover_panel.plan_table.rows()

    def _resolve_caption_rows(self, source: str = "voiceover") -> list:
        from core.caption_export import caption_rows, caption_rows_from_document  # noqa: PLC0415
        from core.scene_objects import load_document  # noqa: PLC0415

        if source == "project":
            doc = self.control_panel.caption_document()
            rows = caption_rows_from_document(doc) if doc else []
            if not rows and self.project is not None and self.project.scene_doc_path.is_file():
                rows = caption_rows_from_document(load_document(self.project.scene_doc_path))
            return rows

        panel = self.voiceover_panel
        if panel.transcript.is_dirty():
            rows = caption_rows(panel.transcript.export_rows())
            if rows:
                return rows
        if panel.plan_table.captions_edited():
            rows = caption_rows(panel.plan_table.caption_rows())
            if rows:
                return rows
        edited = panel.transcript.export_rows()
        if edited:
            return caption_rows(edited)
        rows = caption_rows(self._vo2m_state.get("captions") or [])
        if rows:
            return rows
        rows = caption_rows((self._vo2m_state.get("transcription") or {}).get("segments") or [])
        if rows:
            return rows
        return self._resolve_caption_rows(source="project")

    def _export_project_captions(self, fmt: str) -> None:
        self._vo2m_export_captions(fmt, source="project")

    def _vo2m_export_captions(self, fmt: str, source: str = "voiceover",
                              target_path: str = "") -> Optional[Path]:
        from core.caption_export import (  # noqa: PLC0415
            FORMATS,
            default_subtitle_name,
            export_summary,
            write_subtitles,
        )

        fmt = (fmt or "srt").lower().lstrip(".")
        if fmt not in FORMATS:
            msg = f"Unsupported caption format '{fmt}'."
            self.voiceover_panel.transcript.set_export_status(msg)
            self.control_panel.set_export_status(msg)
            QMessageBox.warning(self, "Export Captions", msg)
            return None

        rows = self._resolve_caption_rows(source=source)
        if not rows:
            msg = "No caption lines are available to export yet."
            self.voiceover_panel.transcript.set_export_status(msg)
            self.control_panel.set_export_status(msg)
            QMessageBox.information(self, "Export Captions", msg)
            return None

        chosen = str(target_path or "").strip()
        if not chosen:
            saved_dir = str(getattr(self.settings, "caption_export_dir", "") or "").strip()
            base_dir = (
                saved_dir if saved_dir and Path(saved_dir).is_dir() else (
                    self._vo2m_state.get("folder")
                    or self.voiceover_panel.output_folder()
                    or (str(self.project.root) if self.project else str(Path.home()))
                )
            )
            project_title = (
                self.project.name if source == "project" and self.project is not None
                else (self.voiceover_panel.name.text().strip() or "captions")
            )
            name = default_subtitle_name(project_title, fmt)
            default_target = str(Path(base_dir) / name)
            filters = {
                "srt": "SubRip (*.srt)",
                "vtt": "WebVTT (*.vtt)",
                "txt": "Plain Text (*.txt)",
            }
            chosen, _ = QFileDialog.getSaveFileName(
                self, f"Export {fmt.upper()} Captions", default_target, filters[fmt]
            )
            if not chosen:
                return None

        try:
            written = write_subtitles(rows, chosen, fmt)
        except Exception as exc:  # noqa: BLE001 - surface clear failure message
            err = f"Could not export {fmt.upper()} captions: {exc}"
            self.voiceover_panel.transcript.set_export_status(err)
            self.control_panel.set_export_status(err)
            self.voiceover_panel.append_log(err)
            self.log_line(err, "ERROR")
            QMessageBox.critical(self, "Caption Export Failed", err)
            return None

        self.settings.caption_export_dir = str(written.parent)
        self.settings.save()
        ok_msg = f"Exported {fmt.upper()} captions to {written} · {export_summary(rows)}"
        self.voiceover_panel.transcript.set_export_status(ok_msg)
        self.control_panel.set_export_status(ok_msg)
        self.voiceover_panel.append_log(ok_msg)
        self.status_label.setText(ok_msg)
        self.log_line(ok_msg)
        return written

    def _vo2m_options_changed(self, options) -> None:
        from core.voiceover_options import save_options

        save_options(self.settings, options, self.voiceover_panel.caption_design(),
                     self.voiceover_panel.output_folder())
        self._vo2m_sync_layer_toggles(options)

    def _vo2m_show_preview(self) -> None:
        folder = str((self._vo2m_state or {}).get("folder") or "")
        if folder and Path(folder).is_dir() and (self.project is None or str(self.project.root) != folder):
            self.open_project(Path(folder))
        dock = self.docks.get("preview")
        if dock is not None:
            if not dock.isVisible():
                dock.setVisible(True)
            dock.raise_()
        if self.project is not None and not self.play_timer.isActive():
            self.set_playing(True)

    def _vo2m_sync_layer_toggles(self, options) -> None:
        """Apply Background / Motion Graphics / Captions toggles consistently to preview and render."""
        if self.project is None or not self.project.scene_doc_path.is_file():
            return
        vo2m_folder = str((self._vo2m_state or {}).get("folder") or "")
        if vo2m_folder and Path(vo2m_folder) != self.project.root:
            return
        from core.auto_motion import DEFAULT_PALETTE  # noqa: PLC0415
        from core.scene_objects import load_document  # noqa: PLC0415
        from core.voiceover_motion import _scene_background  # noqa: PLC0415
        from core.voiceover_options import composition_plan  # noqa: PLC0415

        doc = load_document(self.project.scene_doc_path)
        if not isinstance(doc, dict):
            return
        media_dir = self.project.root / "assets" / "media"
        src_file = None
        if media_dir.is_dir():
            for ext in ("source.mp4", "source.mov", "source.mkv", "source.webm", "source.m4v"):
                cand = media_dir / ext
                if cand.is_file():
                    src_file = cand
                    break
        comp = composition_plan(options, src_file is not None)
        palette = doc.get("palette") or DEFAULT_PALETTE
        if comp["include_video"] and src_file is not None:
            rel_src = f"assets/media/{src_file.name}"
            doc["source"] = {
                "src": rel_src, "kind": "video",
                "width": int(self.project.width or 1920),
                "height": int(self.project.height or 1080),
                "fit": "cover", "loop": False,
            }
            doc["background"] = "transparent"
            for scene in doc.get("scenes") or []:
                scene["background"] = {"type": "background", "name": "Background",
                                       "kind": "solid", "color": "#000000", "transparent": True}
        else:
            doc.pop("source", None)
            bg_spec = _scene_background(palette, comp)
            doc["background"] = str(palette.get("background") or "#0b0f16")
            for scene in doc.get("scenes") or []:
                scene["background"] = dict(bg_spec)
        for scene in doc.get("scenes") or []:
            for obj in scene.get("objects") or []:
                if obj.get("caption"):
                    obj["visible"] = bool(options.generate_captions)
                else:
                    obj["visible"] = bool(options.generate_motion_graphics)
        media_block = doc.setdefault("media", {})
        media_block["captions"] = bool(options.generate_captions)
        media_block["motion_only"] = bool(options.motion_only)
        media_block["transparent"] = bool(comp["transparent"] or comp["include_video"])
        media_block["background_mode"] = comp["background_mode"]
        text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
        tmp = self.project.scene_doc_path.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(self.project.scene_doc_path)
        self.project.scene_document = doc
        from core.hyperframes import (  # noqa: PLC0415
            is_hyperframes_project,
            update_hyperframes_layer_toggles,
        )

        is_hf = is_hyperframes_project(self.project.root)
        if is_hf:
            rel_src = f"assets/media/{src_file.name}" if (comp["include_video"] and src_file is not None) else ""
            update_hyperframes_layer_toggles(
                self.project.root, options, palette=palette, source_video_rel=rel_src
            )
        if self.page_ready:
            try:
                if is_hf:
                    self.preview.view.reload()
                else:
                    self.preview.view.page().runJavaScript(
                        f"if (window.MFSceneDoc && window.MFSceneDoc.applyDocument) "
                        f"window.MFSceneDoc.applyDocument({json.dumps(doc, ensure_ascii=False)});"
                    )
            except Exception:  # noqa: BLE001
                pass
        self._refresh_project_caption_availability()

    def _media_thumbnail(self, media: dict):
        """Video poster frame for the Voiceover to Motion upload slot."""
        from PySide6.QtGui import QPixmap
        if not self.ffmpeg.available:
            return None
        try:
            from config.settings import TEMP_OUTPUT_ROOT
            from utils.ffmpeg_utils import extract_poster
            target_dir = TEMP_OUTPUT_ROOT / "thumbs"
            target_dir.mkdir(parents=True, exist_ok=True)
            out = target_dir / f"thumb_{Path(media['path']).stem}.png"
            if extract_poster(self.ffmpeg.ffmpeg, media["path"], str(out),
                              min(1.0, float(media.get("duration") or 0.5) / 2)):
                return QPixmap(str(out))
        except Exception:  # noqa: BLE001 - a thumbnail is optional
            return None
        return None

    def _vo2m_media_changed(self, video: str, voiceover: str) -> None:
        """Inspect the chosen uploads and show real duration / format information."""
        from core.media_analysis import MediaAnalysisError, inspect_media

        details = {}
        media_error = ""
        inspected: Dict[str, Dict] = {}
        for kind, path in (("video", video), ("voiceover", voiceover)):
            if not path:
                continue
            try:
                media = inspect_media(path, self.ffmpeg, allow_silent_video=(kind == "video"))
            except MediaAnalysisError as exc:
                details[kind] = {"path": path, "detail": f"{exc}"}
                if kind == "video":
                    media_error = str(exc)
                elif not media_error:
                    media_error = str(exc)
                continue
            inspected[kind] = media
            parts = [f"{media['duration']:.2f}s", media.get("format_name", "")]
            if media.get("is_video"):
                parts += [f"{media['width']}x{media['height']}", f"{media['fps']:.2f} fps"]
            if media.get("sample_rate"):
                parts.append(f"{media['sample_rate']} Hz")
            parts.append(media.get("audio_codec") or "no audio")
            details[kind] = {"path": path, "detail": " · ".join(p for p in parts if p)}
        video_info = inspected.get("video") or {}
        if video and video_info and not video_info.get("has_audio") and not inspected.get("voiceover"):
            media_error = (
                "The uploaded video contains no audio stream. Upload a separate voiceover audio file "
                "or choose a video with embedded audio."
            )
        self._vo2m_media_error = media_error
        panel = self.voiceover_panel
        panel.set_media_details(details.get("video"), details.get("voiceover"))
        if video:
            panel.set_video_thumbnail(
                self._media_thumbnail({"path": video, "duration": 2.0}))
        self._vo2m_state = {}
        panel.retry_button.setProperty("can_retry", False)
        panel.retry_button.setEnabled(False)
        self._refresh_voiceover_generation_readiness()

    def _audio_media_info(self, path: str) -> Dict:
        from core.media_analysis import inspect_media

        try:
            return inspect_media(path, self.ffmpeg, allow_silent_video=True)
        except Exception:  # noqa: BLE001 - already reported by media_changed
            return {}

    def _vo2m_task_providers(self):
        """The four stage provider configurations (Audio Settings default fallback)."""
        from core.ai.task_providers import TaskProviders

        from core.ai.task_providers import AUTO, WHISPER, StageProvider
        providers = TaskProviders()
        providers.set("speech", StageProvider(provider=WHISPER))
        for stage in ("vision", "planning", "code"):
            providers.set(stage, StageProvider(provider=AUTO))
        provider = str(getattr(self.settings, "ai_provider", "") or "")
        model = str(getattr(self.settings, "ai_model", "") or "")
        base = str(getattr(self.settings, "ai_base_url", "") or "")
        if getattr(self.settings, "use_custom_provider", False):
            custom = self.ai_manager.custom.default_config()
            if custom is not None:
                provider, model, base = custom.display_name(), custom.model, ""
        providers.fallback_provider = provider
        providers.fallback_model = model
        providers.fallback_base_url = base
        return providers

    def _vo2m_dimensions(self, video_info: Dict, preserve_source: bool = True,
                         prompt_text: str = "") -> tuple:
        from core.ai.style_presets import build_generation_spec
        from core.prompt_settings import resolve_project_settings

        width, height, fps = 1920, 1080, 30
        has_video_dims = bool(video_info.get("width") and video_info.get("height"))
        if has_video_dims:
            width, height = int(video_info["width"]), int(video_info["height"])
            fps = int(round(video_info.get("fps") or 30)) or 30
        if (not has_video_dims or not preserve_source) and bool(getattr(self.settings, "motion_rules_enabled", True)):
            try:
                spec = build_generation_spec(self.settings)
                width, height = int(spec.rules.width), int(spec.rules.height)
            except Exception:  # noqa: BLE001 - fallback stays safe
                pass
        if prompt_text and prompt_text.strip():
            resolved = resolve_project_settings(
                prompt_text,
                ui_settings={"width": width, "height": height, "fps": fps,
                             "duration": float(video_info.get("duration") or 15.0)},
            )
            if not preserve_source:
                width, height = resolved.width, resolved.height
            if resolved.sources.get("fps") == "prompt":
                fps = resolved.fps
        return width, height, fps

    def _vo2m_output_folder(self) -> Optional[Path]:
        folder = self.voiceover_panel.output_folder()
        if folder and Path(folder).is_dir():
            return Path(folder)
        for candidate in (
            getattr(self.settings, "vo2m_output_dir", ""),
            getattr(self.settings, "default_output_dir", ""),
        ):
            if candidate and Path(candidate).is_dir():
                self.voiceover_panel.set_output_folder(candidate)
                return Path(candidate)
        video, voiceover = self.voiceover_panel.media_paths()
        for source in (video, voiceover):
            if source and Path(source).is_file() and Path(source).parent.is_dir():
                return Path(source).parent
        start = str(self.project.root.parent) if self.project else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose a folder for the generated project", start)
        if not chosen:
            return None
        self.voiceover_panel.set_output_folder(chosen)
        self.settings.vo2m_output_dir = chosen
        return Path(chosen)

    def _vo2m_worker(self, run_generation: bool, previous=None):
        """Build the pipeline worker for the current panel state."""
        from core.ai.style_presets import build_generation_spec, BUILTIN_PRESETS
        from core.ai.motion_rules import MotionRules
        from core.auto_motion import palette_from_rules
        from workers.voiceover_motion_worker import VoiceoverMotionWorker

        video, voiceover = self.voiceover_panel.media_paths()
        options = self.voiceover_panel.options()
        video_info = self._audio_media_info(video) if video else {}
        has_video_dims = bool(video_info.get("width") and video_info.get("height"))
        preserve_source = has_video_dims and not options.motion_only
        width, height, fps = self._vo2m_dimensions(
            video_info, preserve_source=preserve_source,
            prompt_text=self.voiceover_panel.prompt_text(),
        )
        rules_enabled = bool(getattr(self.settings, "motion_rules_enabled", True))
        rules_spec = build_generation_spec(self.settings) if rules_enabled else None
        motion_style = next((preset for preset in BUILTIN_PRESETS
                             if preset.name == self.voiceover_panel.motion_style()), None)
        if motion_style is not None:
            if not preserve_source:
                width, height = motion_style.width, motion_style.height
            if not rules_enabled:
                rules_spec = type("StyleSpec", (), {"rules": motion_style})()
            else:
                selected = MotionRules.from_dict(motion_style.to_dict())
                selected.width, selected.height = width, height
                if rules_spec is not None:
                    selected.palette = rules_spec.rules.palette
                    selected.engine = rules_spec.rules.engine
                rules_spec = type("StyleSpec", (), {"rules": selected})()
        if previous is None:
            previous = dict(self._vo2m_state or {}) if self._vo2m_state.get("media") else {}
        return VoiceoverMotionWorker(
            self.ai_manager, self._vo2m_task_providers(), video, voiceover, options,
            self._vo2m_output_folder(),
            project_name=self.voiceover_panel.name.text().strip() or "Voiceover Motion",
            ffmpeg=self.ffmpeg, width=width, height=height, fps=fps,
            caption_design=self.voiceover_panel.caption_design(),
            asset_block=self._generation_asset_block(),
            asset_registry=self._generation_registry(), motion_rules_enabled=rules_enabled,
            palette=palette_from_rules(rules_spec), previous=previous,
            generate_fn=self._vo2m_generate, run_generation=run_generation, parent=self)

    def _vo2m_generate(self, system_prompt: str, user_prompt: str) -> str:
        """Legacy planning call through the global provider (tests/plugins only)."""
        providers = self._vo2m_task_providers()
        config = providers.resolve("planning", lambda: (self.settings.ai_provider,
                                                         self.settings.ai_model,
                                                         self.settings.ai_base_url))
        from core.ai.task_providers import resolve_key

        return self.ai_manager.generate(
            config["provider"], config["model"], system_prompt, user_prompt,
            api_key=resolve_key(self.ai_manager, config["provider"]) or None,
            base_url=config.get("base_url", ""), stream=False,
            max_output_tokens=int(config.get("options", {}).get("max_tokens") or 8192))

    def _vo2m_connect(self, worker) -> None:
        panel = self.voiceover_panel
        worker.progress.connect(panel.set_stage)
        worker.plan_ready.connect(self._vo2m_on_plan_ready)
        worker.error.connect(self._vo2m_on_error)
        worker.cancelled.connect(panel.set_cancelled)
        worker.result.connect(self._vo2m_on_result)
        worker.finished.connect(lambda: self._vo2m_on_stopped(worker))
        self.vo2m_worker = worker

    def _check_voiceover_busy(self) -> bool:
        if self.vo2m_worker is not None and self.vo2m_worker.isRunning():
            QMessageBox.information(self, "Voiceover to Motion",
                                    "The pipeline is already running. Cancel it first.")
            return True
        return False

    def start_voiceover_analysis(self) -> None:
        """Stages 1-5: media → speech → video → plan → professional prompt."""
        if self._check_voiceover_busy():
            return
        panel = self.voiceover_panel
        video, voiceover = panel.media_paths()
        if not video and not voiceover:
            QMessageBox.information(self, "Voiceover to Motion",
                                    "Upload a video, a voiceover, or both first.")
            return
        worker = self._vo2m_worker(run_generation=False)
        worker.skip_analysis = bool(self._vo2m_state.get("skip_video"))
        self._vo2m_connect(worker)
        panel.clear_log()
        panel.retry_button.setProperty("can_retry", False)
        panel.set_running("preparing", "Starting analysis…")
        self.show_voiceover_motion()
        worker.start()

    def start_voiceover_generation(self, name: str, prompt_override: str) -> None:
        """Stages 6-7: generate the project from the approved plan and preview it."""
        if self._check_voiceover_busy():
            return
        panel = self.voiceover_panel
        video, _voiceover = panel.media_paths()
        if not video:
            QMessageBox.information(self, "Voiceover to Motion", "Upload a video before generating.")
            return
        if getattr(self, "_vo2m_media_error", ""):
            QMessageBox.warning(self, "Invalid media", self._vo2m_media_error)
            return
        whisper_ready, ai_ready, reason, _tooltip = self._voiceover_prerequisite_status()
        if not (whisper_ready and ai_ready):
            QMessageBox.information(self, "Global AI configuration", reason)
            self.open_ai_settings()
            whisper_ready, ai_ready, reason, _tooltip = self._voiceover_prerequisite_status()
            if not (whisper_ready and ai_ready):
                return
        options = panel.options()
        if options.blocked():
            QMessageBox.information(self, "Voiceover to Motion", options.blocked())
            return
        # Only reuse intermediates whose source media and settings still match.
        if self._vo2m_state and (self._vo2m_state.get("options") != options.to_dict() or
                                 self._vo2m_state.get("caption_design") not in (None, panel.caption_design())):
            self._vo2m_state = {}
        previous = dict(self._vo2m_state or {}) if self._vo2m_state.get("media") else {}
        worker = self._vo2m_worker(run_generation=True, previous=previous)
        edited_prompt = str(prompt_override or "").strip()
        if edited_prompt and edited_prompt != str(previous.get("prompt") or ""):
            worker.prompt = edited_prompt
        self._vo2m_connect(worker)
        panel.clear_log()
        panel.set_running("preparing", "Preparing media and starting automatic generation…")
        self.show_voiceover_motion()
        worker.start()

    def cancel_voiceover(self) -> None:
        worker = getattr(self, "vo2m_worker", None)
        if worker is not None and worker.isRunning():
            worker.cancel()
            self.voiceover_panel.set_stage("generating", "Cancellation requested…", 0)

    def retry_voiceover(self) -> None:
        """Retry from the failed stage, reusing every stage that already succeeded."""
        if self._check_voiceover_busy():
            return
        self.start_voiceover_generation(self.voiceover_panel.name.text().strip(),
                                        self.voiceover_panel.prompt_text())

    def _vo2m_apply_corrections(self, corrections: dict) -> None:
        worker_state = self._vo2m_state
        if not worker_state.get("transcription"):
            self.voiceover_panel.append_log("Run Analyze & Create Plan before editing the transcript.")
            return

        duration = float((worker_state.get("media") or {}).get("duration") or 0.0)
        existing = list(worker_state["transcription"].get("segments") or [])
        segments = []
        for index, segment in enumerate(existing):
            segment = dict(segment)
            entry = (corrections or {}).get(str(index), (corrections or {}).get(index))
            if isinstance(entry, dict):
                if entry.get("text") and str(entry["text"]).strip():
                    segment["text"] = str(entry["text"]).strip()
                for key in ("start", "end"):
                    if entry.get(key) is not None:
                        try:
                            val = max(0.0, float(entry[key]))
                            if duration > 0:
                                val = min(duration, val)
                            segment[key] = round(val, 3)
                        except (TypeError, ValueError):
                            pass
                if float(segment.get("end", 0)) <= float(segment.get("start", 0)):
                    segment["end"] = round(float(segment.get("start", 0)) + 0.1, 3)
            elif entry and str(entry).strip():
                segment["text"] = str(entry).strip()
            segments.append(segment)
        # Preserve any newly added lines beyond the original segment count.
        extra_idx = len(existing)
        while str(extra_idx) in (corrections or {}) or extra_idx in (corrections or {}):
            entry = (corrections or {}).get(str(extra_idx), (corrections or {}).get(extra_idx))
            if isinstance(entry, dict) and str(entry.get("text") or "").strip():
                start = max(0.0, float(entry.get("start") or 0.0))
                end = max(start + 0.05, float(entry.get("end") or (start + 0.5)))
                segments.append({"text": str(entry["text"]).strip(),
                                 "start": round(start, 3), "end": round(end, 3)})
            extra_idx += 1
        worker_state["transcription"]["segments"] = segments
        worker_state["transcription"]["transcript"] = " ".join(s["text"] for s in segments)
        lang = worker_state["transcription"].get("language", "und")
        # Preserve the exact edited timing and text from the editor without splitting.
        worker_state["captions"] = [
            {
                "text": str(s.get("text") or "").strip(),
                "start": float(s.get("start") or 0.0),
                "end": max(float(s.get("start") or 0.0) + 0.05, float(s.get("end") or 0.0)),
                "language": lang,
            }
            for s in segments
            if str(s.get("text") or "").strip()
        ]
        self.voiceover_panel.set_transcription(worker_state["transcription"],
                                               worker_state["captions"])
        self.voiceover_panel.append_log("Transcript & timing corrections applied · captions updated.")

    def open_voiceover_providers(self) -> None:
        from core.ai.task_providers import STAGE_LABELS, TaskProviders
        from ui.voiceover_provider_dialog import VoiceoverProviderDialog

        dialog = VoiceoverProviderDialog(self.settings, self.ai_manager, self)
        install_wheel_guard(dialog)
        if dialog.exec() == VoiceoverProviderDialog.Accepted:
            self.ai_manager.reload_custom(self.settings)
            providers = TaskProviders.from_dict(self.settings.task_providers or {})
            self._refresh_voiceover_generation_readiness()
            self.log_line("Voiceover to Motion providers saved · "
                          + "; ".join(f"{STAGE_LABELS[s]}={providers.get(s).display()}"
                                      for s in providers.stages))

    def _vo2m_on_plan_ready(self, payload: dict) -> None:
        """Store the analysis + plan and show it in the panel (before generation)."""
        from core.voiceover_motion import build_professional_prompt, PlanEntry
        from core.voiceover_options import caption_preset, composition_plan

        panel = self.voiceover_panel
        self._vo2m_state = {
            "media": payload.get("media") or {},
            "transcription": payload.get("transcription") or {},
            "source_fingerprints": payload.get("source_fingerprints") or {},
            "plan_rows": payload.get("plan_rows") or [],
            "prompt": payload.get("prompt") or "",
            "captions": payload.get("captions") or [],
            "understanding": payload.get("understanding") or {},
            "options": self.voiceover_panel.options().to_dict(),
            "caption_design": panel.caption_design(),
        }
        panel.set_transcription(self._vo2m_state["transcription"],
                                self._vo2m_state["captions"])

        def rebuild_prompt() -> str:
            # Regenerated from the (possibly edited) plan table.
            rows = panel.plan_table.rows() or self._vo2m_state["plan_rows"]
            plan = [entry for entry in (PlanEntry.from_dict(row, index)
                                        for index, row in enumerate(rows)) if entry is not None]
            media = dict(self._vo2m_state.get("media") or {})
            media["language"] = self._vo2m_state["transcription"].get("language_name") or \
                self._vo2m_state["transcription"].get("language", "und")
            understanding = self._vo2m_understanding()
            assets = [str(a.rel) for a in self.asset_panel.manager.assets] if self.project else []
            prompt = build_professional_prompt(
                plan, media, panel.options(), caption_preset(panel.caption_design()),
                understanding=understanding, assets=assets)
            segments = self._vo2m_state["transcription"].get("segments") or []
            timeline = "\n".join(
                f"{float(item.get('start') or 0):.3f}–{float(item.get('end') or 0):.3f}s "
                f"[{item.get('detected_language') or media['language']}] "
                f"{item.get('original_text') or item.get('text') or ''}" for item in segments)
            return (prompt + "\n\nCOMPLETE TIMESTAMPED TRANSCRIPT (authoritative):\n" + timeline
                    + "\n\nExact timeline synchronization is mandatory: start/end each visual at its "
                      "planned source-media timestamp, allow only intentional overlap, and synchronize "
                      "to playback/seeking rather than arbitrary sequential delays.")

        panel.set_plan(self._vo2m_state["plan_rows"], builder=rebuild_prompt)
        panel.set_prompt(self._vo2m_state["prompt"])
        media = self._vo2m_state["media"]
        language = self._vo2m_state["transcription"].get("language_name") or \
            self._vo2m_state["transcription"].get("language", "und")
        comp = composition_plan(panel.options(), bool(media.get("is_video")))
        lines = [
            f"Media · {float(media.get('duration') or 0):.2f}s · language {language}",
            f"Plan · {len(self._vo2m_state['plan_rows'])} scene(s) · composition {comp['composition']}",
            f"Speech · {len(self._vo2m_state['transcription'].get('segments') or [])} segment(s) · "
            f"{len(self._vo2m_state['captions'])} caption line(s)",
        ]
        understanding = self._vo2m_state.get("understanding") or {}
        if understanding:
            lines.append(f"Video · {len(understanding.get('observations') or [])} observation(s) · "
                         f"{len(understanding.get('scene_changes') or [])} scene change(s) · "
                         f"faces {(understanding.get('faces') or {}).get('tracks', 0)}")
        panel.media_summary.set_lines(lines)
        for warning in payload.get("warnings") or []:
            panel.append_log(f"Note: {warning}")
        self.log_line(f"Voiceover to Motion plan ready · {len(self._vo2m_state['plan_rows'])} scene(s)")

    def _vo2m_understanding(self):
        """Video observations of the analysed run (None when no video was analysed)."""
        from core.video_understanding import VideoUnderstanding, understanding_from_dict

        data = (self._vo2m_state or {}).get("understanding") or {}
        if not data:
            return None
        understanding = understanding_from_dict(data)
        return understanding if isinstance(understanding, VideoUnderstanding) else None

    def _vo2m_on_error(self, stage: str, message: str, hint: str = "") -> None:
        self.voiceover_panel.set_error(stage, message, hint)
        self.log_line(f"Voiceover to Motion failed ({stage}): {message}", "ERROR")

    def _vo2m_on_stopped(self, worker) -> None:
        if getattr(self, "vo2m_worker", None) is worker:
            self.vo2m_worker = None

    def _vo2m_on_result(self, payload: dict) -> None:
        """Persist the outcome and open the generated project in the existing preview."""
        panel = self.voiceover_panel
        folder = Path(payload.get("folder") or "")
        timing = payload.get("timing") or {}
        if payload.get("stopped") and not folder:
            panel.set_finished("Plan ready")
            return
        self._vo2m_state["folder"] = str(folder)
        self._vo2m_state["timing"] = timing
        self._vo2m_state["source_fingerprints"] = payload.get("source_fingerprints") or \
            self._vo2m_state.get("source_fingerprints", {})
        checks = payload.get("checks") or []
        panel.set_finished(f"Ready · {folder.name if folder.name else ''}")
        panel.set_result([
            f"Generated: {folder}",
            f"Scenes {timing.get('scenes', 0)} · covered {timing.get('covered', 0):.2f}s of "
            f"{timing.get('duration', 0):.2f}s · "
            + ("complete" if timing.get("complete") else f"gaps {timing.get('gaps')}"),
            "Checks: " + ", ".join(f"{c['check']} {'OK' if c['ok'] else 'FAILED'}" for c in checks),
        ], payload.get("warnings") or [])
        self.log_line(f"Voiceover to Motion ready · {folder} · {timing.get('scenes')} scene(s)")
        if folder.is_dir():
            self.open_project(folder)
            if bool(self.voiceover_panel.options().generate_captions) and not checks:
                panel.append_log("Open the Control Panel (Ctrl+E) to edit any scene object.")

    def _current_ui_project_settings(self, rules_spec=None, source_project=None) -> dict:
        """Collect explicit UI/project settings with precedence below explicit prompt settings
        unless explicitly locked by the AI Assistant panel or Inspector controls."""
        panel = getattr(getattr(self, "bottom", None), "ai_panel", None)
        panel_cfg = panel.generation_settings() if hasattr(panel, "generation_settings") else {}
        panel_explicit = panel.explicit_fields() if hasattr(panel, "explicit_fields") else set()
        if source_project is not None:
            ui = {
                "width": int(source_project.width),
                "height": int(source_project.height),
                "aspect_ratio": aspect_ratio.ratio_label(source_project.width, source_project.height),
                "fps": int(source_project.fps),
                "duration": float(source_project.duration),
            }
            if "aspect_ratio" in panel_explicit and panel_cfg:
                ui["width"] = int(panel_cfg["width"])
                ui["height"] = int(panel_cfg["height"])
                ui["aspect_ratio"] = str(panel_cfg["aspect_ratio"])
                ui["resolution"] = str(panel_cfg["resolution"])
            if "fps" in panel_explicit and panel_cfg:
                ui["fps"] = int(panel_cfg["fps"])
            if "duration" in panel_explicit and panel_cfg:
                ui["duration"] = float(panel_cfg["duration_seconds"])
            return ui
        ui = {}
        if panel_cfg:
            ui.update({
                "width": int(panel_cfg["width"]),
                "height": int(panel_cfg["height"]),
                "aspect_ratio": str(panel_cfg["aspect_ratio"]),
                "resolution": str(panel_cfg["resolution"]),
                "fps": int(panel_cfg["fps"]),
                "duration": float(panel_cfg.get("duration_seconds") or panel_cfg.get("duration") or 10.0),
            })
        elif self.project is not None:
            ui.update(self.inspector.current_settings_dict(default_duration=float(self.project.duration or 15.0)))
        if "duration" in getattr(self, "_ai_manual_overrides", set()) and self.project is not None:
            insp = self.inspector.current_settings_dict(default_duration=float(self.project.duration or 15.0))
            if "duration" in insp:
                ui["duration"] = insp["duration"]
        if not ui and rules_spec is not None and getattr(rules_spec, "rules", None) is not None:
            ui["width"] = int(rules_spec.rules.width)
            ui["height"] = int(rules_spec.rules.height)
            ui["aspect_ratio"] = str(rules_spec.rules.ratio_label or "")
        return ui

    def _effective_ai_manual_overrides(self) -> set[str]:
        panel = getattr(getattr(self, "bottom", None), "ai_panel", None)
        panel_explicit = panel.explicit_fields() if hasattr(panel, "explicit_fields") else set()
        return set(getattr(self, "_ai_manual_overrides", set())) | set(panel_explicit)

    def _on_ai_generation_settings_changed(self, cfg: dict) -> None:
        if not isinstance(cfg, dict):
            return
        self.settings.ai_generation_aspect = str(cfg.get("aspect_choice") or cfg.get("aspect_ratio") or "16:9")
        self.settings.ai_generation_resolution = str(cfg.get("resolution") or "1080p")
        self.settings.ai_generation_fps = int(cfg.get("fps") or 30)
        if cfg.get("duration_seconds") is not None:
            self.settings.ai_generation_duration = float(cfg["duration_seconds"])
            self.settings.ai_generation_duration_custom = bool(cfg.get("duration_is_custom", False))
        if cfg.get("width") and cfg.get("height"):
            self.settings.ai_generation_custom_width = int(cfg["width"])
            self.settings.ai_generation_custom_height = int(cfg["height"])
        self._on_ai_prompt_settings_detected(None)

    def _on_inspector_manual_setting_changed(self, field_name: str) -> None:
        if not hasattr(self, "_ai_manual_overrides"):
            self._ai_manual_overrides = set()
        if field_name in ("width", "height", "aspect_ratio", "orientation"):
            self._ai_manual_overrides.update({"width", "height", "aspect_ratio", "resolution"})
        else:
            self._ai_manual_overrides.add(field_name)
        panel = self.bottom.ai_panel
        detection = panel.refresh_detected_settings() if hasattr(panel, "refresh_detected_settings") else None
        if detection is not None and detection.has_any:
            from core.prompt_settings import resolve_project_settings
            resolved = resolve_project_settings(
                panel.prompt.toPlainText(),
                ui_settings=self._current_ui_project_settings(),
                manual_overrides=self._effective_ai_manual_overrides(),
            )
            panel.set_detected_banner(resolved.banner_text)

    def _on_ai_prompt_settings_detected(self, detection) -> None:
        sig = detection.signature() if detection is not None else None
        if detection is not None and sig != getattr(self, "_ai_prompt_last_signature", None):
            self._ai_prompt_last_signature = sig
            self._ai_manual_overrides = set()
        from core.ai.style_presets import build_generation_spec
        from core.prompt_settings import resolve_project_settings

        rules_spec = build_generation_spec(self.settings) if bool(getattr(self.settings, "motion_rules_enabled", True)) else None
        resolved = resolve_project_settings(
            self.bottom.ai_panel.prompt.toPlainText(),
            ui_settings=self._current_ui_project_settings(rules_spec=rules_spec),
            manual_overrides=self._effective_ai_manual_overrides(),
        )
        self.bottom.ai_panel.set_detected_banner(resolved.banner_text)

    def start_ai_generation(self, prompt: str, _parent_folder: str, name: str,
                            modify_existing: bool, _asset_paths: str) -> None:
        from PySide6.QtWidgets import QFileDialog
        from core.ai.rule_engine import RuleEngine
        from core.ai.style_presets import build_generation_spec
        from core.ai.prompt_manager import build_system_prompt
        from core.prompt_settings import resolve_project_settings
        if self.ai_worker is not None and self.ai_worker.isRunning():
            QMessageBox.information(self, "AI generation", "A generation is already running. Cancel it before starting another.")
            return
        if not prompt.strip():
            QMessageBox.information(self, "AI Assistant", "Enter a motion-graphics request first.")
            return
        provider, model, api_key = self._resolve_ai_target()
        if provider is None:
            return
        source_project = self.project if modify_existing else None
        rules_enabled = (source_project.motion_rules_enabled if source_project is not None
                         else bool(getattr(self.settings, "motion_rules_enabled", True)))
        generation_settings = self.settings
        if not rules_enabled:
            import copy
            generation_settings = copy.copy(self.settings)
            generation_settings.motion_rules_enabled = False
        rules_spec = build_generation_spec(generation_settings)
        ui_settings = self._current_ui_project_settings(rules_spec=rules_spec, source_project=source_project)
        overrides = self._effective_ai_manual_overrides()
        resolved = resolve_project_settings(
            prompt, ui_settings=ui_settings, manual_overrides=overrides, conflict_policy="prefer_aspect"
        )
        aspect_conflict = next((c for c in resolved.conflicts if c.field == "aspect_resolution"), None)
        if aspect_conflict is not None and self.isVisible() and not getattr(self, "_skip_prompt_conflict_dialog", False):
            box = QMessageBox(self)
            box.setWindowTitle("Resolve conflicting prompt settings")
            box.setText(aspect_conflict.message)
            box.setInformativeText("Choose which dimensions to use for canvas, preview and export:")
            btn_aspect = box.addButton(f"Use {aspect_conflict.aspect_choice}", QMessageBox.AcceptRole)
            res_w, res_h = aspect_conflict.resolution_choice
            btn_res = box.addButton(f"Use {res_w}×{res_h}", QMessageBox.ActionRole)
            btn_cancel = box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(btn_aspect)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_cancel:
                return
            policy = "prefer_resolution" if clicked == btn_res else "prefer_aspect"
            resolved = resolve_project_settings(
                prompt, ui_settings=ui_settings, manual_overrides=overrides, conflict_policy=policy
            )
        self.bottom.ai_panel.set_detected_banner(resolved.banner_text)
        if source_project is not None:
            confirm = QMessageBox.question(
                self, "Create a project version",
                f"Inspect the current project and create a separate AI version?\n\nOriginal files will not be overwritten.\n{source_project.root}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if confirm != QMessageBox.Yes:
                return
            if not source_project.root.is_dir():
                QMessageBox.warning(self, "AI Assistant", "The current project folder is no longer available.")
                return
            parent_folder = source_project.root.parent
            project_context = inspect_project(source_project.root)
            assets = [asset.rel for asset in self.asset_panel.manager.assets
                      if asset.kind in ("image", "video", "audio", "font", "other")]
        else:
            start = str(self.project.root.parent) if self.project else str(Path.home())
            folder = QFileDialog.getExistingDirectory(self, "Choose a folder for the new AI project", start)
            if not folder:
                return
            parent_folder = Path(folder)
            project_context = ""
            assets = []
        if rules_spec is not None and getattr(rules_spec, "rules", None) is not None:
            if (int(rules_spec.rules.width) != resolved.width or int(rules_spec.rules.height) != resolved.height):
                import copy
                updated_rules = copy.deepcopy(rules_spec.rules)
                updated_rules.width = resolved.width
                updated_rules.height = resolved.height
                updated_rules.aspect_ratio = resolved.aspect_ratio if resolved.aspect_ratio in ("9:16", "16:9", "1:1", "4:5", "3:2") else "custom"
                rules_spec = RuleEngine(generation_settings).build_spec(updated_rules, rules_spec.effort, prompt)
        technical_output = resolved.to_technical_dict()
        # Editable Scene Objects is a separate, independent setting: it only changes
        # how the graphic is represented (a scene document of editable objects).
        editable = bool(getattr(self.settings, "editable_scene_objects_enabled", False))
        current_document = None
        if editable:
            from core.ai.prompt_manager import (build_editable_scene_system_prompt,
                                                build_editable_scene_user_prompt)
            if source_project is not None and getattr(source_project, "editable_scene_objects", False):
                from core.scene_objects import load_document, sanitize_for_ai
                doc = load_document(source_project.scene_doc_path)
                current_document = sanitize_for_ai(doc) if isinstance(doc, dict) else None
            system_prompt = build_editable_scene_system_prompt(
                rules_spec, rules_enabled=rules_enabled,
                width=int(technical_output["width"]), height=int(technical_output["height"]))
            user_prompt = build_editable_scene_user_prompt(
                prompt, project_context, assets,
                mode="modify" if source_project else "generate",
                rules_spec=rules_spec, rules_enabled=rules_enabled,
                technical_output=technical_output, current_document=current_document,
                asset_block=self._generation_asset_block())
        else:
            system_prompt = build_system_prompt(rules_spec, rules_enabled=rules_enabled)
            user_prompt = build_user_prompt(
                prompt, project_context, assets,
                mode="modify" if source_project else "generate",
                rules_spec=rules_spec, rules_enabled=rules_enabled,
                technical_output=technical_output,
                asset_block=self._generation_asset_block())
        self._ai_last_request = (prompt, name, bool(source_project))
        worker = AIGenerationWorker(
            self.ai_manager, provider, model, system_prompt, user_prompt,
            parent_folder=parent_folder, project_name=name or "AI Motion",
            existing_root=source_project.root if source_project else None,
            api_key=api_key, parent=self,
            base_url=self.settings.ai_base_url if provider in CUSTOM_BASE_URLS else "",
            stream=bool(getattr(self.settings, "ai_streaming", True)),
            rules_spec=rules_spec,
            rules_enabled=rules_enabled,
            editable_scene_objects=editable,
            technical=technical_output,
            current_document=current_document if editable else None,
            # Asset-aware generation: registry for reference validation/repair.
            asset_registry=self._generation_registry(),
        )
        panel = self.bottom.ai_panel
        panel.set_running(provider, model)
        # Make the AI Assistant the visible panel during generation. Inside the
        # tabified right-hand dock (Control Panel / Inspector / AI) the AI panel is
        # usually NOT the front tab, so streamed progress would otherwise run
        # invisibly until the user clicked the tab — which looks like the request
        # "starting late".
        ai_dock = self.docks.get("ai")
        if ai_dock is not None:
            if not ai_dock.isVisible():
                ai_dock.setVisible(True)
            ai_dock.raise_()
        if editable:
            panel.set_editable_objects(True)
        if rules_spec is not None:
            panel.set_rules_applied(rules_spec.summary_lines())
        else:
            panel.set_rules_applied(["No active style preset; following the user brief and technical constraints."]
                                    if rules_enabled else [])
        worker.progress.connect(panel.set_progress)
        worker.chunk.connect(panel.append_chunk)
        worker.phase.connect(panel.set_phase)
        worker.rules_summary.connect(
            lambda text: panel.set_rules_applied(text.splitlines() if text else []))
        worker.error.connect(self._on_ai_error)
        worker.cancelled.connect(panel.set_cancelled)
        worker.result.connect(self._on_ai_result)
        worker.finished.connect(lambda: self._on_ai_worker_stopped(worker))
        self.ai_worker = worker
        worker.start()

    def cancel_ai_generation(self) -> None:
        if self.ai_worker is not None and self.ai_worker.isRunning():
            self.ai_worker.cancel()
            self.bottom.ai_panel.progress.set_status("Cancellation requested · waiting for the provider stream to stop…")
        else:
            self.cancel_auto_generation()

    def _on_ai_worker_stopped(self, worker) -> None:
        self._log_ai_timings(worker)
        if self.ai_worker is worker:
            self.ai_worker = None
        self.bottom.ai_panel.disconnect_worker()

    def _log_ai_timings(self, worker) -> None:
        '''Log the measured stage timings (submitted → request → first token → complete).'''
        report = worker.timing_report() if hasattr(worker, "timing_report") else ""
        if report:
            self.log_line(report)

    def _on_ai_error(self, message: str) -> None:
        self.bottom.ai_panel.set_error(message)
        self.log_line(f"AI generation failed: {message}", "ERROR")

    # ------------------------------------------------------------------
    # AI asset-aware generation
    # ------------------------------------------------------------------
    def _asset_analysis_target(self):
        """Provider/model/key used for asset vision analysis (may be text-only)."""
        return self._resolve_ai_target()

    def open_assets_dialog(self) -> None:
        from ui.assets_dialog import AssetsDialog
        if self.project is None:
            QMessageBox.information(
                self, "Assets",
                "Open a project first — uploaded assets are stored inside the "
                "project folder and reused by future generations.")
            return
        provider, model, api_key = self._asset_analysis_target()
        dialog = AssetsDialog(
            self._asset_registry, self.ai_manager, provider or "", model or "",
            api_key or "",
            base_url=self.settings.ai_base_url if provider in CUSTOM_BASE_URLS else "",
            parent=self)
        dialog.exec()
        dialog.apply_selection()
        selected = dialog.selected_records()
        self.log_line(
            f"Project assets · {len(selected)} selected of {len(self._asset_registry.records)} "
            "for the next generation")
        self.bottom.ai_panel.set_project(self.project, self.asset_panel.manager.assets)

    def _generation_asset_block(self) -> str:
        """Asset inventory + rules for the next generation (empty = no assets)."""
        registry = self._generation_registry()
        if registry is None:
            return ""
        from core.ai.asset_context import build_asset_block
        return build_asset_block(registry)

    def _generation_registry(self):
        """Registry used for generation: only when it has selected assets."""
        registry = self._asset_registry
        if registry is None or not any(r.selected for r in registry.records):
            return None
        return registry

    def _on_ai_result(self, folder: str, warnings: list, summary: str, files: list) -> None:
        from PySide6.QtWidgets import QMessageBox
        self.bottom.ai_panel.set_result(folder, warnings, summary, files)
        self.log_line(f"AI project generated · {summary} · {len(files)} file(s) → {folder}")
        if warnings:
            detail = "Generated project is untrusted and will run in the existing browser preview sandbox. Review its code before rendering.\n\n" + "\n".join(warnings)
            reply = QMessageBox.warning(self, "Review generated project", detail,
                                        QMessageBox.Open | QMessageBox.Cancel, QMessageBox.Cancel)
            if reply != QMessageBox.Open:
                return
        self.open_project(Path(folder))

    # ------------------------------------------------------------------
    # AI Repair Project / AI Edit Project
    # ------------------------------------------------------------------
    def _repair_panel(self):
        return getattr(self.bottom, "repair_panel", None)

    def scan_current_project(self) -> None:
        """Scan the open project and show what the validator currently detects."""
        panel = self._repair_panel()
        if self.project is None or panel is None:
            return
        from core.ai.project_modifier import collect_errors, locate_tools
        node, eslint = locate_tools()
        panel.set_running("repair")
        panel.set_progress("Scanning project files…", "repair")
        try:
            errors, files = collect_errors(self.project.root, node, eslint)
        except Exception as exc:   # noqa: BLE001
            panel.set_error(f"Scan failed: {exc}", "repair")
            return
        panel.repair_progress.set_finished(
            f"Scan complete · {len(files)} file(s) · {len(errors)} error(s)")
        if errors:
            panel.repair_errors_label.setText(f"Detected errors: {len(errors)}")
            for err in errors[:40]:
                panel.set_progress(f"[{err.severity}] {err.source} in {err.relative}: {err.message}", "repair")
        else:
            panel.repair_errors_label.setText("No errors detected · project passes validation.")
            panel.set_progress("No errors detected.", "repair")
        panel.set_finished_buttons("repair")
        self.log_line(f"Project scan · {len(files)} file(s) · {len(errors)} error(s)")

    def _resolve_repair_engine(self):
        """Provider/model/key for repair/edit; reuses the configured AI provider."""
        provider, model, api_key = self._resolve_ai_target()
        if provider is None:
            return None
        return provider, model, api_key

    def _start_repair_worker(self, mode: str, instruction: str = "") -> None:
        from workers.ai_repair_edit_worker import AIRepairEditWorker
        panel = self._repair_panel()
        if self.project is None or panel is None:
            return
        if self.ai_worker is not None and self.ai_worker.isRunning():
            QMessageBox.information(self, "AI", "A generation is already running. Cancel it first.")
            return
        if self._repair_worker is not None and self._repair_worker.isRunning():
            QMessageBox.information(self, "AI", "A repair/edit is already running.")
            return
        target = self._resolve_repair_engine()
        if target is None:
            return
        provider, model, api_key = target
        self.set_playing(False)
        panel.set_running(mode)
        worker = AIRepairEditWorker(
            self.project.root, self.ai_manager, provider, model, api_key,
            base_url=self.settings.ai_base_url if provider in CUSTOM_BASE_URLS else "",
            stream=bool(getattr(self.settings, "ai_streaming", True)),
            instruction=instruction, mode=mode, parent=self)
        worker.progress.connect(lambda msg: panel.set_progress(msg, mode))
        worker.error.connect(lambda msg: self._on_repair_error(msg, mode))
        worker.cancelled.connect(lambda: panel.set_cancelled(mode))
        worker.result.connect(lambda folder, ok, res: self._on_repair_result(folder, ok, res, mode))
        worker.finished.connect(lambda: self._on_repair_worker_stopped(worker))
        self._repair_worker = worker
        worker.start()

    def start_ai_repair(self) -> None:
        if self.project is None:
            return
        answer = QMessageBox.question(
            self, "AI Repair Project",
            f"Repair the open project in place?\n\n{self.project.root}\n\n"
            "Only files that need repair are modified. A backup snapshot is taken "
            "and Undo Repair restores the previous files.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self._start_repair_worker("repair")

    def start_ai_edit(self, instruction: str) -> None:
        if self.project is None:
            return
        if not instruction.strip():
            QMessageBox.information(self, "AI Edit", "Describe the change first.")
            return
        answer = QMessageBox.question(
            self, "AI Edit Project",
            "Apply this change to the open project?\n\n" + instruction.strip()[:500]
            + "\n\nA backup snapshot is taken; Undo restores the previous files.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self._start_repair_worker("edit", instruction.strip())

    def _on_repair_worker_stopped(self, worker) -> None:
        if self._repair_worker is worker:
            self._repair_worker = None

    def _on_repair_error(self, message: str, mode: str) -> None:
        panel = self._repair_panel()
        if panel is not None:
            panel.set_error(message, mode)
        self.log_line(f"AI {mode} failed: {message}", "ERROR")

    def _on_repair_result(self, folder: str, ok: bool, engine_result, mode: str) -> None:
        panel = self._repair_panel()
        if panel is not None:
            panel.show_result(mode, ok, engine_result)
            self._last_ai_engine = engine_result.engine
            panel.set_undo_available(True)
        self.log_line((engine_result.report or "").replace("\n", " | "))
        for err in getattr(engine_result, "validation_errors", [])[:18]:
            self.log_line(f"Remaining: [{err.source}] {err.relative}: {err.message}", "WARNING")
        # Reload the same project into the existing preview (no new project).
        self.open_project(Path(folder), quiet=True)

    def undo_ai_modification(self) -> None:
        engine = self._last_ai_engine
        panel = self._repair_panel()
        if engine is None:
            QMessageBox.information(self, "Undo AI", "No AI repair or edit found for this project.")
            return
        answer = QMessageBox.question(self, "Undo AI change",
                                      "Restore the project files to the state before the last AI change?",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            restored = engine.undo()
        except Exception as exc:   # noqa: BLE001
            QMessageBox.warning(self, "Undo failed", str(exc))
            return
        self.log_line(f"AI change undone · {len(restored)} file(s) restored")
        self._last_ai_engine = None
        if panel is not None:
            panel.set_undo_available(False)
        self.open_project(self.project.root, quiet=True) if self.project else None

    # ------------------------------------------------------------------
    # Settings / help
    # ------------------------------------------------------------------
    def open_motion_rules(self) -> None:
        """Open the Motion Graphics Rules settings section."""
        if self.project is not None:
            self.settings.motion_rules_enabled = self.project.motion_rules_enabled
        dialog = MotionRulesDialog(self.settings, self.ai_manager, self)
        install_wheel_guard(dialog)
        dialog.exec()
        # Persist preset/application state and refresh the Rules Applied summary.
        StylePresetStore(self.settings, builtin_presets=BUILTIN_PRESETS).sync_to_settings()
        self.settings.save()
        if self.project is not None:
            self.project.motion_rules_enabled = bool(self.settings.motion_rules_enabled)
            try:
                self.project.save(settings_dir())
            except Exception as exc:
                self.log_line(f"Could not persist project Motion Graphics Rules mode: {exc}", "WARNING")
        self._update_ai_panel()
        applied = self.settings.active_style_preset if self.settings.motion_rules_enabled else ""
        rules = StylePresetStore(self.settings, builtin_presets=BUILTIN_PRESETS).active() if applied else None
        if rules is not None:
            self.log_line(f"Motion graphics rules applied · {rules.name} · {rules.ratio_label}")
            from core.ai.rule_engine import RuleEngine
            spec = RuleEngine().build_spec(rules, self.settings.ai_effort, "")
            self.bottom.ai_panel.set_rules_applied(spec.summary_lines())
        else:
            self.bottom.ai_panel.set_rules_applied([])

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self.ffmpeg, self, hardware=self.hardware)
        install_wheel_guard(dialog)
        if dialog.exec() == SettingsDialog.Accepted:
            self.settings.save()
            old_ffmpeg = self.ffmpeg.ffmpeg
            self.ffmpeg = detect_ffmpeg(self.settings.ffmpeg_path, self.settings.ffprobe_path)
            self.browser.channel = self.settings.chromium_channel
            self.export_settings.use_nvenc = bool(self.settings.auto_hardware_encoder)
            self.export_settings.encoder = self.settings.encoder_preference or "auto"
            self.export_settings.threads = int(self.settings.render_threads or 0)
            if old_ffmpeg != self.ffmpeg.ffmpeg:
                from utils import hardware as hw_mod

                hw_mod.reset_cache()
                QTimer.singleShot(200, self._detect_hardware)
            self._update_ffmpeg_status()
            editable = bool(getattr(self.settings, "editable_scene_objects_enabled", False))
            self.log_line("Settings saved · " + self.ffmpeg.status_text()
                          + f" · Editable Scene Objects {'ON' if editable else 'OFF'}")
            self._update_ai_panel()
            # The setting is read at generation time; an already generated project
            # keeps the representation it was created with.
            if self._editable_project():
                self._refresh_scene_editing()

    def show_help(self) -> None:
        try:
            info = collect_system_info()
        except Exception:
            info = None
        HelpDialog(self.ffmpeg, info, self).exec()

    def open_support(self) -> None:
        from ui.support_dialog import SupportDialog
        SupportDialog(self).exec()

    # ------------------------------------------------------------------
    # Export / render queue
    # ------------------------------------------------------------------
    def open_export(self) -> None:
        if not self.project:
            QMessageBox.information(self, "No project", "Open or create a project before rendering.")
            return
        if not self.ffmpeg.available:
            reply = QMessageBox.warning(
                self, "FFmpeg not found",
                "FFmpeg / FFprobe were not detected, so rendering cannot start.\n\n"
                "Install FFmpeg and set the path in Settings, then try again.\n\nOpen Settings now?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                self.open_settings()
            return
        if self.play_timer.isActive():
            self.set_playing(False)
        base = self.export_settings.clone()
        # Part 4: default to the original project dimensions; the dialog lets the
        # user pick an aspect preset or custom size for this export only.
        if base.size_mode == "project" or (base.width, base.height) == (self.project.width, self.project.height):
            base.size_mode = "project"
        base.width, base.height, base.fps = self.project.width, self.project.height, self.project.fps
        base.aspect_key = getattr(self.project, "aspect_key", "") or base.aspect_key
        base.composition = getattr(self.project, "composition", "fit") or "fit"
        base.encoder = self.settings.encoder_preference or "auto"
        base.threads = int(self.settings.render_threads or 0)
        base.duration = self.project.duration
        base.perf_mode = self.render_mode
        base.use_nvenc = bool(self.settings.auto_hardware_encoder) and self._hw_available()
        # Auto Motion Graphics: the user's original narration is muxed into the
        # export untouched (never replaced by synthesized speech).
        narration = self.project.narration_audio_path if hasattr(self.project, "narration_audio_path") else None
        if narration is not None:
            base.audio_source = str(narration)
            self.log_line(f"Export narration: {narration.name} (original voiceover)")
        if not base.output_dir:
            base.output_dir = self.settings.default_output_dir
        dialog = ExportDialog(self.project, base, self.ffmpeg, self)
        # Keep the dialog inside the usable screen before it is shown (small
        # laptops / display scaling), and stop hover-wheel from editing values.
        fit_dialog_to_screen(dialog, margin=36, minimum_width=480)
        install_wheel_guard(dialog)
        if dialog.exec() != ExportDialog.Accepted:
            return
        s = dialog.settings()
        self.export_settings = s
        # Remember the encoder/threads choice as the app default (persisted).
        self.settings.encoder_preference = s.encoder or "auto"
        self.settings.render_threads = int(s.threads or 0)
        self.settings.save()
        self.enqueue_render(s, start=True)

    def enqueue_render(self, settings: ExportSettings, start: bool = True) -> None:
        if not self.project:
            return
        job = RenderJob(
            name=f"{self.project.name} · {settings.width}x{settings.height}@{settings.fps}",
            project_root=self.project.root,
            entry=self.project.entry,
            settings=settings,
            output_path=settings.output_path(),
        )
        self.queue.add(job)
        self.bottom.queue_panel.add_job(job)
        if hasattr(self, "bottom_workspace"):
            self.bottom_workspace.setVisible(True)
            self.bottom_workspace.select_tab("queue", expand=True)
        self._refresh_bottom_status_strip()
        self.log_line(f"Queued render: {job.name} → {job.output_path}")
        self.inspector.set_last_render("Queued: " + job.output_path.name)
        if start:
            self.start_render_worker()

    def start_render_worker(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        pending = [j for j in self.queue.jobs if j.status == JobStatus.QUEUED]
        if not pending:
            return
        worker = RenderWorker(pending, self.ffmpeg, self.settings.chromium_channel, self,
                              gpu=self._effective_gpu(), cdp_capture=bool(self.settings.capture_cdp))
        worker.job_progress.connect(self._on_job_progress)
        worker.job_status.connect(self._on_job_status)
        worker.job_finished.connect(self._on_job_finished)
        worker.job_output.connect(self._on_job_output)
        worker.job_started.connect(self._on_job_started)
        worker.log_message.connect(lambda msg: self.log_line(msg, "INFO"))
        worker.queue_done.connect(self._on_queue_done)
        worker.frame_stats.connect(self.bottom.resource_monitor.set_job)
        self.worker = worker
        self._job_started_at = time.time()
        self.bottom.resource_monitor.set_encoder(self._hw_available() or "libx264 (CPU)")
        self.worker.start()
        self.queue_progress.setVisible(True)
        self.log_line(f"Render started ({len(pending)} job(s))")

    def _job_by_id(self, job_id: str) -> Optional[RenderJob]:
        return self.queue.get(job_id)

    def _on_job_started(self, job_id: str) -> None:
        job = self._job_by_id(job_id)
        if job:
            self.bottom.queue_panel.update_job(job)

    def _on_job_progress(self, job_id: str, pct: float, frame: int, total: int,
                         speed: float, eta) -> None:
        job = self._job_by_id(job_id)
        if not job:
            return
        job.progress = pct
        job.current_frame = frame
        job.total_frames = total
        job.speed_fps = speed
        job.eta_seconds = eta if isinstance(eta, (int, float)) else None
        self.bottom.queue_panel.update_job(job)
        self.queue_progress.setValue(int(pct * 1000))
        self.queue_summary.setText(job.progress_text)
        self._refresh_bottom_status_strip()

    def _on_job_status(self, job_id: str, status: str, message: str) -> None:
        job = self._job_by_id(job_id)
        if not job:
            return
        try:
            job.status = JobStatus(status)
        except ValueError:
            pass
        job.message = message
        self.bottom.queue_panel.update_job(job)
        self.log_line(f"[{job.name}] {status}: {message}")
        self._refresh_bottom_status_strip()

    def _on_job_finished(self, job_id: str, ok: bool, message: str) -> None:
        job = self._job_by_id(job_id)
        if not job:
            return
        self.bottom.queue_panel.update_job(job)
        self.bottom.resource_monitor.set_idle("Render finished" if ok else "Render failed")
        self._refresh_bottom_status_strip()
        if ok:
            detail = message
            summary = job.validation.get("summary") if job.validation else None
            if summary:
                detail += (f" · {summary['width']}x{summary['height']} {summary['video_codec']} "
                           f"{summary['duration']:.2f}s")
            self.inspector.set_last_render(f"{job.output_path.name} · {job.elapsed:.1f}s")
            self.status_label.setText(f"Render complete: {job.output_path}")
            self.log_line(f"Render complete → {job.output_path} ({detail})")
            if job.validation.get("warning"):
                self.log_line("Validation warning: " + str(job.validation["warning"]), "WARNING")
        else:
            if job.status == JobStatus.FAILED:
                QMessageBox.warning(self, "Render failed",
                                    f"Job '{job.name}' failed:\n\n{job.error or message}")

    def _on_job_output(self, job_id: str, path: str) -> None:
        job = self._job_by_id(job_id)
        if job:
            job.output_path = Path(path)

    def _on_queue_done(self) -> None:
        self.queue_progress.setVisible(False)
        self.queue_summary.setText("")
        self.log_line("Render queue finished")
        self.bottom.resource_monitor.set_idle("Idle")
        self.worker = None
        self._refresh_bottom_status_strip()

    def cancel_job(self, job_id: str) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel_job(job_id)
            self.log_line(f"Cancelling job {job_id}")
        else:
            job = self._job_by_id(job_id)
            if job and job.status == JobStatus.QUEUED:
                job.status = JobStatus.CANCELLED
                self.bottom.queue_panel.update_job(job)

    def cancel_all(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel_all()
            self.log_line("Cancelling all render jobs", "WARNING")

    def clear_finished_jobs(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Rendering", "Wait for the current render(s) to finish or cancel them first.")
            return
        finished = [j.id for j in self.queue.jobs if j.status.finished]
        for job_id in finished:
            self.bottom.queue_panel.remove_job(job_id)
        self.queue.clear_finished()

    def open_output_path(self, path: str) -> None:
        p = Path(path)
        if not p.exists():
            QMessageBox.information(self, "Not found", f"The output file no longer exists:\n{path}")
            return
        if p.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    # ------------------------------------------------------------------
    def closeEvent(self, event):  # noqa: N802
        auto_worker = getattr(self, "auto_worker", None)
        if auto_worker is not None and auto_worker.isRunning():
            reply = QMessageBox.question(
                self, "Automatic generation in progress",
                "An automatic motion-graphics generation is still running. Cancel it and quit?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            auto_worker.cancel()
            auto_worker.wait(5000)
        if self.ai_worker is not None and self.ai_worker.isRunning():
            reply = QMessageBox.question(
                self, "AI generation in progress",
                "An AI generation request is still running. Cancel it and quit?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            self.ai_worker.cancel()
            self.ai_worker.wait(5000)
        if self.worker is not None and self.worker.isRunning():
            reply = QMessageBox.question(
                self, "Render in progress",
                "A render is still running. Cancel it and quit?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            self.worker.cancel_all()
            self.worker.wait(8000)
        if self._snapshot is not None:
            self._snapshot.stop()
        try:
            self.bottom.resource_monitor_sampler.stop()
        except Exception:
            pass
        try:
            self.settings.save()
        except Exception:
            pass
        try:
            self.browser.shutdown()
        except Exception:
            pass
        if self.server is not None:
            self.server.stop()
        event.accept()
