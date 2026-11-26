"""Chaquopy Android APK embedded Python entrypoint (runs inside APK with zero external Python)."""

from __future__ import annotations

import os
import threading
from pathlib import Path

_LOCK = threading.Lock()
_STARTED = False
_ASSISTANT = None


class _AndroidHeadlessSpeaker:
    def speak(self, text: str, lang: str = "en", **_kw) -> None:
        cb = _kw.get("on_start_playing")
        if cb:
            try:
                cb()
            except Exception:
                pass


class _AndroidSignal:
    def emit(self, *_a, **_kw) -> None:
        pass

    def connect(self, *_a, **_kw) -> None:
        pass


class _AndroidSignals:
    def __getattr__(self, _name: str):
        return _AndroidSignal()


class _AndroidAssistantShim:
    def __init__(self) -> None:
        self.speaker = _AndroidHeadlessSpeaker()
        self.signals = _AndroidSignals()
        self.wake_word_activated = True
        self.input_paused = False
        self.shutdown_flag = False

    def display_output(self, text: str) -> None:
        try:
            from web_ui import broadcast_event
            broadcast_event("text", {"category": "system", "text": text})
        except Exception:
            pass


def start_services(app_files_dir: str = "") -> str:
    """Start SQLite DB, Web UI (:8000), LAN Discovery, and Multi-Transport File Server."""
    global _STARTED, _ASSISTANT
    with _LOCK:
        if app_files_dir:
            os.environ["ANDROID_PRIVATE"] = app_files_dir
            Path(app_files_dir, ".jarvis_assistant").mkdir(parents=True, exist_ok=True)
        if _STARTED:
            return "already_running"

        from database import init_db
        from web_ui import start_web_server
        from file_transfer import start_file_server
        from file_transfer.discovery import start_discovery_service

        init_db()
        _ASSISTANT = _AndroidAssistantShim()
        start_web_server(port=8000)
        start_file_server(_ASSISTANT)
        start_discovery_service(_ASSISTANT)
        _STARTED = True
        return "started"


def restart_services(app_files_dir: str = "") -> str:
    """Cleanly stop and restart embedded Python services (triggered by Long-Press Power / notification)."""
    global _STARTED, _ASSISTANT
    with _LOCK:
        try:
            from file_transfer import stop_file_server
            from file_transfer.discovery import stop_discovery_service
            stop_file_server()
            stop_discovery_service()
        except Exception:
            pass
        _STARTED = False
        _ASSISTANT = None
    return start_services(app_files_dir)
