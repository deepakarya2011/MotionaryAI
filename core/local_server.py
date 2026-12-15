"""A tiny threaded, loopback-only static HTTP server for serving project folders."""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading
from functools import partial
from pathlib import Path
from typing import Optional

from utils.logger import get_logger

log = get_logger("server")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".webm": "video/webm",
        ".mp4": "video/mp4",
        ".m4a": "audio/mp4",
        ".mov": "video/quicktime",
        ".svg": "image/svg+xml",
    }

    def log_message(self, fmt, *args):  # silence per-request console spam
        pass

    def log_error(self, fmt, *args):
        log.debug("http: " + fmt, *args)

    def end_headers(self):
        # Avoid stale cached files while iterating on a project.
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):
        self._byte_range = None
        range_hdr = self.headers.get("Range")
        if not range_hdr or not range_hdr.startswith("bytes="):
            return super().send_head()
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            return super().send_head()
        size = path.stat().st_size
        spec = range_hdr[6:].split(",", 1)[0].strip()
        start_s, _, end_s = spec.partition("-")
        try:
            if start_s == "":
                suffix = int(end_s)
                start = max(0, size - suffix)
                end = size - 1
            else:
                start = int(start_s)
                end = int(end_s) if end_s else size - 1
        except ValueError:
            self.send_error(416, "Invalid Range")
            return None
        if start < 0 or end < start or start >= size:
            self.send_error(416, "Requested Range Not Satisfiable")
            return None
        end = min(end, size - 1)
        f = path.open("rb")
        f.seek(start)
        self._byte_range = (start, end)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        return f

    def copyfile(self, source, outputfile):
        byte_range = getattr(self, "_byte_range", None)
        if not byte_range:
            return super().copyfile(source, outputfile)
        remaining = byte_range[1] - byte_range[0] + 1
        while remaining > 0:
            chunk = source.read(min(65536, remaining))
            if not chunk:
                break
            try:
                outputfile.write(chunk)
            except (ConnectionResetError, BrokenPipeError, OSError):
                break
            remaining -= len(chunk)


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LocalServer:
    """Serves a single directory on 127.0.0.1:<random port>."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory).resolve()
        self._httpd: Optional[_ThreadingServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def url_for(self, relative: str) -> str:
        rel = str(relative).replace("\\", "/").lstrip("/")
        from urllib.parse import quote

        return self.base_url + quote(rel)

    def start(self) -> str:
        if self._httpd is not None:
            return self.base_url
        handler = partial(_QuietHandler, directory=str(self.directory))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self._httpd = _ThreadingServer(("127.0.0.1", port), handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="mf-http", daemon=True)
        self._thread.start()
        log.info("Serving %s at %s", self.directory, self.base_url)
        return self.base_url

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self.port = 0

    def __enter__(self) -> "LocalServer":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
