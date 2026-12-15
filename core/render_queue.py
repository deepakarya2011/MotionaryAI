"""Render queue: jobs, statuses and a Qt-free queue model."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from core.export_settings import ExportSettings


class JobStatus(str, Enum):
    QUEUED = "Queued"
    PREPARING = "Preparing"
    RENDERING = "Rendering"
    ENCODING = "Encoding"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"

    @property
    def finished(self) -> bool:
        return self in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)


@dataclass
class RenderJob:
    name: str
    project_root: Path
    entry: str
    settings: ExportSettings
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    entry_file: str = ""
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    current_frame: int = 0
    total_frames: int = 0
    message: str = ""
    output_path: Path = field(default_factory=Path)
    frames_dir: Path = field(default_factory=Path)
    control_mode: str = ""
    created: float = field(default_factory=time.time)
    started: Optional[float] = None
    finished: Optional[float] = None
    error: str = ""
    speed_fps: float = 0.0
    eta_seconds: Optional[float] = None
    validation: Dict = field(default_factory=dict)

    @property
    def elapsed(self) -> float:
        end = self.finished or time.time()
        start = self.started or end
        return max(0.0, end - start)

    @property
    def progress_text(self) -> str:
        if self.status == JobStatus.ENCODING:
            return f"Encoding {self.progress * 100:.0f}%"
        if self.total_frames:
            return f"Frame {self.current_frame}/{self.total_frames} ({self.progress * 100:.1f}%)"
        return self.status.value

    @property
    def eta_text(self) -> str:
        if self.eta_seconds is None or self.status.finished:
            return "—"
        s = int(self.eta_seconds)
        return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


class RenderQueue:
    """Qt-free queue model; the GUI subscribes through the worker's signals."""

    def __init__(self) -> None:
        self.jobs: List[RenderJob] = []

    def add(self, job: RenderJob) -> RenderJob:
        self.jobs.append(job)
        return job

    def get(self, job_id: str) -> Optional[RenderJob]:
        return next((j for j in self.jobs if j.id == job_id), None)

    def pending(self) -> List[RenderJob]:
        return [j for j in self.jobs if j.status == JobStatus.QUEUED]

    def active(self) -> Optional[RenderJob]:
        for j in self.jobs:
            if j.status in (JobStatus.PREPARING, JobStatus.RENDERING, JobStatus.ENCODING):
                return j
        return None

    def clear_finished(self) -> None:
        self.jobs = [j for j in self.jobs if not j.status.finished]

    @property
    def completed_count(self) -> int:
        return sum(1 for j in self.jobs if j.status == JobStatus.COMPLETED)

    @property
    def failed_count(self) -> int:
        return sum(1 for j in self.jobs if j.status == JobStatus.FAILED)
