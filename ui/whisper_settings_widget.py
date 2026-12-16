"""Local Whisper Speech-to-Text settings widget and background workers.

Shared by AI Provider Settings (:mod:`ui.ai_settings_dialog`) and Voiceover to
Motion Provider Settings (:mod:`ui.voiceover_provider_dialog`).  All network
downloads, dependency installs, and test transcriptions run in background
``QThread`` workers so the UI never freezes.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.settings_layout import FlowLayout, install_wheel_guard
from core.ai.local_whisper_provider import (
    DEFAULT_MODEL,
    PROVIDER_LABEL,
    TASKS,
    WHISPER_LANGUAGES,
    WHISPER_MODELS,
    WhisperError,
    WhisperSettings,
    WhisperStatus,
    choose_device,
    compatibility_warning,
    default_cache_dir,
    delete_model,
    detect_status,
    download_model,
    install_hint,
    install_whisper_environment,
    loaded_models,
    model_status,
    test_transcription,
    unload,
)


class _WhisperOpWorker(QThread):
    """Runs model download, dependency install, or test transcription off the GUI thread."""

    progress_msg = Signal(str, int)  # message, percent (-1 = indeterminate)
    finished_ok = Signal(str, object)
    failed = Signal(str, str)       # op, error message
    cancelled = Signal(str)

    def __init__(self, op: str, settings: WhisperSettings, model: str = "",
                 ffmpeg: str = "", parent=None):
        super().__init__(parent)
        self.op = op
        self.settings = settings
        self.model = model or settings.model
        self.ffmpeg = ffmpeg
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            if self.op == "download":
                self._run_download()
            elif self.op == "install":
                self._run_install()
            elif self.op == "test":
                self._run_test()
            else:
                self.failed.emit(self.op, f"Unknown operation '{self.op}'.")
        except WhisperError as exc:
            if self.cancel_event.is_set() or "cancelled" in str(exc).lower():
                self.cancelled.emit(self.op)
            else:
                self.failed.emit(self.op, str(exc))
        except Exception as exc:  # noqa: BLE001 - surfaced cleanly in UI
            if self.cancel_event.is_set():
                self.cancelled.emit(self.op)
            else:
                self.failed.emit(self.op, f"{type(exc).__name__}: {exc}")

    def _run_download(self) -> None:
        st = detect_status(self.settings, ffmpeg=self.ffmpeg or None)
        dev = choose_device(self.settings.device, self.model, st.gpu_memory_mb,
                            st.cuda_available)["device"]

        def on_bytes(done_b: int, total_b: int) -> None:
            mb_done = done_b / (1024 * 1024)
            if total_b > 0:
                pct = int(min(100, round(100.0 * done_b / total_b)))
                mb_total = total_b / (1024 * 1024)
                self.progress_msg.emit(
                    f"Downloading '{self.model}'… {mb_done:.1f} / {mb_total:.1f} MB ({pct}%)",
                    pct,
                )
            else:
                self.progress_msg.emit(f"Downloading '{self.model}'… {mb_done:.1f} MB", -1)

        info = download_model(self.settings, self.model, device=dev,
                              progress=on_bytes, cancel=self.cancel_event)
        self.finished_ok.emit("download", info)

    def _run_install(self) -> None:
        def on_msg(msg: str) -> None:
            self.progress_msg.emit(msg, -1)

        info = install_whisper_environment(progress=on_msg, cancel=self.cancel_event)
        self.finished_ok.emit("install", info)

    def _run_test(self) -> None:
        def on_prog(msg: str, processed: float, total: float) -> None:
            pct = int(min(100, round(100.0 * processed / total))) if total > 0 else -1
            detail = f"{msg} ({processed:.1f}s / {total:.1f}s)" if total > 0 else msg
            self.progress_msg.emit(detail, pct)

        payload = test_transcription(self.settings, ffmpeg=self.ffmpeg or None,
                                     on_progress=on_prog, cancel=self.cancel_event)
        self.finished_ok.emit("test", payload)


class LocalWhisperWidget(QWidget):
    """Complete configuration and management UI for the local Whisper provider."""

    changed = Signal()

    def __init__(self, settings: Optional[WhisperSettings] = None,
                 ffmpeg: str = "", parent=None):
        super().__init__(parent)
        self._ffmpeg = ffmpeg or ""
        self._worker: Optional[_WhisperOpWorker] = None
        self._last_failed_op: str = ""
        self._op_started_at: float = 0.0
        self._status: Optional[WhisperStatus] = None
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(500)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        privacy = QLabel(
            f"<b>{PROVIDER_LABEL}</b><br>"
            "Provider type: Local Model (openai-whisper) · No API key required · "
            "Voiceover audio never leaves this computer."
        )
        privacy.setWordWrap(True)
        root.addWidget(privacy)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)

        self.model_combo = QComboBox()
        for m in WHISPER_MODELS:
            tag = "Recommended default" if m.key == DEFAULT_MODEL else m.recommended_for
            label = f"{m.label} (~{m.download_mb} MB disk · ~{m.ram_mb} MB RAM)"
            if tag:
                label += f" — {tag}"
            self.model_combo.addItem(label, m.key)
            self.model_combo.setItemData(
                self.model_combo.count() - 1,
                m.note or m.recommended_for or f"{m.params} parameters",
                Qt.ToolTipRole,
            )
        self.model_combo.currentIndexChanged.connect(self._on_config_changed)
        form.addRow("Model", self.model_combo)

        self.device_combo = QComboBox()
        self.device_combo.addItem("Auto (safest available: CUDA if it fits, else CPU)", "auto")
        self.device_combo.addItem("NVIDIA GPU (CUDA)", "cuda")
        self.device_combo.addItem("CPU", "cpu")
        self.device_combo.currentIndexChanged.connect(self._on_config_changed)
        form.addRow("Device", self.device_combo)

        self.language_combo = QComboBox()
        prioritized = ["", "hi", "en"]
        for code in prioritized:
            if code in WHISPER_LANGUAGES:
                self.language_combo.addItem(WHISPER_LANGUAGES[code], code)
        for code, name in sorted(
            ((c, n) for c, n in WHISPER_LANGUAGES.items() if c not in prioritized),
            key=lambda kv: kv[1],
        ):
            self.language_combo.addItem(name, code)
        self.language_combo.currentIndexChanged.connect(self._on_config_changed)
        form.addRow("Language", self.language_combo)

        self.task_combo = QComboBox()
        for key, label in TASKS.items():
            self.task_combo.addItem(label, key)
        self.task_combo.currentIndexChanged.connect(self._on_config_changed)
        form.addRow("Transcription task", self.task_combo)

        self.word_timestamps_check = QCheckBox("Enable word-level timestamps (optional)")
        self.word_timestamps_check.setToolTip(
            "Produces per-word timing for tighter caption segmentation when supported.")
        self.word_timestamps_check.toggled.connect(self._on_config_changed)
        form.addRow("Timestamps", self.word_timestamps_check)

        cache_row = QHBoxLayout()
        self.cache_edit = QLineEdit()
        self.cache_edit.setPlaceholderText(str(default_cache_dir()))
        self.cache_edit.textChanged.connect(self._on_cache_changed)
        self.browse_cache_btn = QPushButton("Browse…")
        self.browse_cache_btn.clicked.connect(self._browse_cache)
        self.reset_cache_btn = QPushButton("Default")
        self.reset_cache_btn.setToolTip("Reset cache directory to the default location")
        self.reset_cache_btn.clicked.connect(lambda: self.cache_edit.setText(""))
        cache_row.addWidget(self.cache_edit, 1)
        cache_row.addWidget(self.browse_cache_btn)
        cache_row.addWidget(self.reset_cache_btn)
        form.addRow("Model cache dir", cache_row)

        root.addLayout(form)

        self.hardware_warning = QLabel("")
        self.hardware_warning.setObjectName("Muted")
        self.hardware_warning.setWordWrap(True)
        root.addWidget(self.hardware_warning)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.model_status_label = QLabel("")
        self.model_status_label.setObjectName("Muted")
        self.model_status_label.setWordWrap(True)
        root.addWidget(self.model_status_label)

        btn_row1 = FlowLayout(hspacing=6, vspacing=6)
        self.download_btn = QPushButton("Download / Install Model")
        self.download_btn.setObjectName("PrimaryButton")
        self.download_btn.clicked.connect(self.start_download)
        self.cancel_btn = QPushButton("Cancel Download")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_operation)
        self.delete_btn = QPushButton("Delete Model")
        self.delete_btn.clicked.connect(self.confirm_delete_model)
        btn_row1.addWidget(self.download_btn)
        btn_row1.addWidget(self.cancel_btn)
        btn_row1.addWidget(self.delete_btn)
        root.addLayout(btn_row1)

        btn_row2 = FlowLayout(hspacing=6, vspacing=6)
        self.test_btn = QPushButton("Test Transcription")
        self.test_btn.clicked.connect(self.run_test_transcription)
        self.retry_btn = QPushButton("Retry")
        self.retry_btn.setVisible(False)
        self.retry_btn.clicked.connect(self._retry_last)
        self.install_deps_btn = QPushButton("Install Dependencies")
        self.install_deps_btn.setToolTip(install_hint())
        self.install_deps_btn.clicked.connect(self.start_install_deps)
        self.unload_btn = QPushButton("Unload Model")
        self.unload_btn.setToolTip("Free loaded Whisper model weights from RAM/VRAM")
        self.unload_btn.clicked.connect(self._unload_models)
        self.refresh_btn = QPushButton("Refresh Status")
        self.refresh_btn.clicked.connect(self.refresh_status)
        btn_row2.addWidget(self.test_btn)
        btn_row2.addWidget(self.retry_btn)
        btn_row2.addWidget(self.install_deps_btn)
        btn_row2.addWidget(self.unload_btn)
        btn_row2.addWidget(self.refresh_btn)
        root.addLayout(btn_row2)

        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)
        self.elapsed_label = QLabel("")
        self.elapsed_label.setObjectName("Muted")
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.elapsed_label)
        root.addLayout(prog_row)

        self.op_label = QLabel("")
        self.op_label.setObjectName("Muted")
        self.op_label.setWordWrap(True)
        root.addWidget(self.op_label)

        self.load_settings(settings or WhisperSettings())
        install_wheel_guard(self)

    # ------------------------------------------------------------------
    def load_settings(self, settings: WhisperSettings) -> None:
        settings = settings if isinstance(settings, WhisperSettings) else WhisperSettings.from_dict(settings)
        for combo, val in (
            (self.model_combo, settings.model),
            (self.device_combo, settings.device),
            (self.language_combo, settings.language),
            (self.task_combo, settings.task),
        ):
            combo.blockSignals(True)
            idx = combo.findData(val)
            combo.setCurrentIndex(max(0, idx))
            combo.blockSignals(False)
        self.word_timestamps_check.blockSignals(True)
        self.word_timestamps_check.setChecked(bool(settings.word_timestamps))
        self.word_timestamps_check.blockSignals(False)
        self.cache_edit.blockSignals(True)
        self.cache_edit.setText(settings.cache_dir or "")
        self.cache_edit.blockSignals(False)
        self.refresh_status()

    def collect_settings(self) -> WhisperSettings:
        return WhisperSettings(
            model=str(self.model_combo.currentData() or DEFAULT_MODEL),
            device=str(self.device_combo.currentData() or "auto"),
            language=str(self.language_combo.currentData() or ""),
            task=str(self.task_combo.currentData() or "transcribe"),
            word_timestamps=self.word_timestamps_check.isChecked(),
            cache_dir=self.cache_edit.text().strip(),
        )

    # ------------------------------------------------------------------
    def _on_config_changed(self, *_args) -> None:
        self._update_model_info()
        self.changed.emit()

    def _on_cache_changed(self, *_args) -> None:
        self._update_model_info()
        self.changed.emit()

    def _browse_cache(self) -> None:
        start = self.cache_edit.text().strip() or str(default_cache_dir())
        folder = QFileDialog.getExistingDirectory(self, "Choose Whisper Model Cache Directory", start)
        if folder:
            self.cache_edit.setText(folder)

    def refresh_status(self) -> None:
        cfg = self.collect_settings()
        self._status = detect_status(cfg, ffmpeg=self._ffmpeg or None)
        self.status_label.setText(" · ".join(self._status.summary_lines()))
        self.install_deps_btn.setVisible(not self._status.package_installed)
        self._update_model_info()

    def _update_model_info(self) -> None:
        cfg = self.collect_settings()
        st = self._status or detect_status(cfg, ffmpeg=self._ffmpeg or None)
        m_info = model_status(cfg, cfg.model)
        eff_gpu_mb = st.gpu_memory_mb if st.cuda_available else st.hardware_gpu_memory_mb
        warn = compatibility_warning(cfg.model, eff_gpu_mb, cuda_available=st.cuda_available)
        dev_choice = choose_device(cfg.device, cfg.model, st.gpu_memory_mb, st.cuda_available)
        self.hardware_warning.setText(
            f"Resolved execution device: {dev_choice['device'].upper()} ({dev_choice['reason']})"
            + (f"\n{warn}" if warn else "")
        )
        loaded = loaded_models()
        loaded_text = f" · Loaded in memory: {', '.join(loaded)}" if loaded else ""
        if m_info["downloaded"]:
            size_mb = m_info["size_bytes"] / (1024 * 1024)
            self.model_status_label.setText(
                f"Model status: Downloaded ({size_mb:.1f} MB) at {m_info['path']}{loaded_text}"
            )
            self.download_btn.setText("Model Installed")
        else:
            exp_mb = m_info["expected_bytes"] / (1024 * 1024)
            self.model_status_label.setText(
                f"Model status: Not downloaded (~{exp_mb:.0f} MB expected) · Cache: {m_info['cache_dir']}{loaded_text}"
            )
            self.download_btn.setText("Download / Install Model")
        busy = self._worker is not None and self._worker.isRunning()
        self.download_btn.setEnabled(not busy and not m_info["downloaded"])
        self.delete_btn.setEnabled(not busy and bool(m_info["downloaded"]))
        self.unload_btn.setEnabled(not busy and bool(loaded))
        self.test_btn.setEnabled(not busy and st.package_installed)
        self.install_deps_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)

    # ------------------------------------------------------------------
    def _start_worker(self, op: str, status_text: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.retry_btn.setVisible(False)
        self._last_failed_op = ""
        cfg = self.collect_settings()
        self._op_started_at = time.perf_counter()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.elapsed_label.setText("0.0s")
        self.op_label.setText(status_text)
        self._elapsed_timer.start()

        worker = _WhisperOpWorker(op, cfg, cfg.model, self._ffmpeg, self)
        worker.progress_msg.connect(self._on_worker_progress)
        worker.finished_ok.connect(self._on_worker_ok)
        worker.failed.connect(self._on_worker_failed)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.finished.connect(self._on_worker_done)
        self._worker = worker
        self._update_model_info()
        worker.start()

    def _tick_elapsed(self) -> None:
        if self._op_started_at > 0:
            elapsed = time.perf_counter() - self._op_started_at
            self.elapsed_label.setText(f"Elapsed: {elapsed:.1f}s")

    def _on_worker_progress(self, msg: str, pct: int) -> None:
        if pct >= 0:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
        else:
            self.progress_bar.setRange(0, 0)
        self.op_label.setText(msg)

    def _on_worker_ok(self, op: str, result: Any) -> None:
        elapsed = time.perf_counter() - self._op_started_at
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        if op == "download":
            size_mb = (result or {}).get("size_bytes", 0) / (1024 * 1024)
            self.op_label.setText(f"Model downloaded and verified ({size_mb:.1f} MB) in {elapsed:.1f}s.")
        elif op == "install":
            self.op_label.setText(
                f"Whisper {(result or {}).get('version', '')} installed in separate environment "
                f"in {elapsed:.1f}s."
            )
        elif op == "test":
            payload = result or {}
            lang = payload.get("language_name") or payload.get("language") or "und"
            dev = payload.get("device", "cpu")
            segs = len(payload.get("segments") or [])
            self.op_label.setText(
                f"Test transcription OK on {dev.upper()} in {elapsed:.1f}s · "
                f"model={payload.get('model')} · language={lang} · {segs} segment(s)."
            )
        self.refresh_status()

    def _on_worker_failed(self, op: str, message: str) -> None:
        self._last_failed_op = op
        self.retry_btn.setVisible(True)
        self.op_label.setText(f"Error ({op}): {message}")

    def _on_worker_cancelled(self, op: str) -> None:
        self.op_label.setText(f"{op.title()} cancelled.")
        self.refresh_status()

    def _on_worker_done(self) -> None:
        self._elapsed_timer.stop()
        self.progress_bar.setVisible(False)
        self.cancel_btn.setEnabled(False)
        self._update_model_info()

    # ------------------------------------------------------------------
    def start_download(self) -> None:
        cfg = self.collect_settings()
        st = self._status or detect_status(cfg, ffmpeg=self._ffmpeg or None)
        m_info = model_status(cfg, cfg.model)
        if m_info["downloaded"]:
            self.op_label.setText(f"Model '{cfg.model}' is already cached at {m_info['path']}.")
            self._update_model_info()
            return
        eff_gpu_mb = st.gpu_memory_mb if st.cuda_available else st.hardware_gpu_memory_mb
        warn = compatibility_warning(cfg.model, eff_gpu_mb, cuda_available=st.cuda_available)
        exp_mb = m_info["expected_bytes"] / (1024 * 1024)
        msg = (f"Download official OpenAI Whisper '{cfg.model}' weights (~{exp_mb:.0f} MB) into:\n"
               f"{m_info['cache_dir']}?")
        if warn:
            msg += f"\n\n{warn}"
        confirm = QMessageBox.question(
            self, "Download Whisper Model", msg,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if confirm != QMessageBox.Yes:
            return
        self._start_worker("download", f"Preparing to download '{cfg.model}'…")

    def cancel_operation(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.op_label.setText("Cancelling…")

    def confirm_delete_model(self) -> None:
        cfg = self.collect_settings()
        m_info = model_status(cfg, cfg.model)
        if not m_info["downloaded"]:
            return
        size_mb = m_info["size_bytes"] / (1024 * 1024)
        confirm = QMessageBox.question(
            self, "Delete Whisper Model",
            f"Delete cached Whisper model '{cfg.model}' ({size_mb:.1f} MB) from:\n{m_info['path']}?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        if delete_model(cfg, cfg.model):
            self.op_label.setText(f"Deleted cached model '{cfg.model}'.")
        self.refresh_status()

    def start_install_deps(self) -> None:
        confirm = QMessageBox.question(
            self, "Install Whisper Dependencies",
            "Create an isolated '.venv-whisper' environment and install the official "
            "'openai-whisper' package without modifying MotionForge's existing PyTorch/CUDA setup?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if confirm != QMessageBox.Yes:
            return
        self._start_worker("install", "Installing openai-whisper in isolated environment…")

    def run_test_transcription(self) -> None:
        cfg = self.collect_settings()
        m_info = model_status(cfg, cfg.model)
        if not m_info["downloaded"]:
            reply = QMessageBox.question(
                self, "Model not cached",
                f"Whisper model '{cfg.model}' is not downloaded yet. Download it first before running "
                "Test Transcription?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if reply == QMessageBox.Yes:
                self.start_download()
            return
        self._start_worker("test", f"Running local test transcription with '{cfg.model}'…")

    def _retry_last(self) -> None:
        op = self._last_failed_op
        if op == "download":
            self.start_download()
        elif op == "install":
            self.start_install_deps()
        elif op == "test":
            self.run_test_transcription()

    def _unload_models(self) -> None:
        count = unload()
        self.op_label.setText(f"Unloaded {count} Whisper model(s) from memory.")
        self._update_model_info()
