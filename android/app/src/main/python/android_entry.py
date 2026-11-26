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


def publish_event(category: str, text: str) -> None:
    """Forward offline Kotlin voice/translation events into the local Web UI SSE feed."""
    try:
        from web_ui import broadcast_event

        broadcast_event("text", {"category": category, "text": text})
    except Exception:
        pass


def get_status_summary() -> str:
    return (
        "Jarvis Mobile Runtime: Offline Wake Word ('Jarvis'), "
        "Whisper Small INT8 ASR, Silero VAD, Piper EN TTS, and NLLB-200 ONNX Translator."
    )


def process_voice_command(text: str, whisper_lang: str = "en", last_src_nllb: str = "eng_Latn") -> str:
    """Route a transcribed mobile voice/text utterance using core Jarvis parsers."""
    import json
    import re

    clean = (text or "").strip()
    lower = re.sub(r"[^\w\s]", "", clean.lower()).strip()

    if lower in {"stop", "exit", "quit", "sleep", "go to sleep", "goodbye"}:
        return json.dumps({"action": "sleep", "reply": "Standing by. Say Jarvis anytime."})

    if "wifi" in lower or "wi fi" in lower or "wlan" in lower:
        return json.dumps({"action": "wifi_settings", "reply": "Opening Wi-Fi settings."})

    if "bluetooth" in lower:
        return json.dumps({"action": "bluetooth_settings", "reply": "Opening Bluetooth settings."})

    try:
        from config import LANGUAGE_LABELS, LANGUAGE_NAMES, NLLB_LANGS
        from commands_translation import parse_translation_query
    except Exception:
        LANGUAGE_LABELS = {"en": "English", "hi": "Hindi", "gu": "Gujarati", "fr": "French", "es": "Spanish"}
        LANGUAGE_NAMES = {
            "english": "en",
            "hindi": "hi",
            "gujarati": "gu",
            "french": "fr",
            "spanish": "es",
        }
        NLLB_LANGS = {
            "en": "eng_Latn",
            "hi": "hin_Deva",
            "gu": "guj_Gujr",
            "fr": "fra_Latn",
            "es": "spa_Latn",
        }
        parse_translation_query = None

    tgt_short = None
    source_text = clean
    if parse_translation_query is not None:
        tgt_short, parsed_sentence = parse_translation_query(clean)
        if parsed_sentence:
            source_text = parsed_sentence

    if not tgt_short:
        for name, code in sorted(LANGUAGE_NAMES.items(), key=lambda kv: len(kv[0]), reverse=True):
            if re.search(rf"\b(?:to|into|in)\s+{re.escape(name)}\b", lower):
                tgt_short = code
                break

    if tgt_short and tgt_short in NLLB_LANGS:
        trimmed = re.sub(
            r"^\s*(?:please\s+)?(?:translate|how do you say|say)\s+",
            "",
            source_text,
            flags=re.IGNORECASE,
        ).strip()
        lang_pattern = "|".join(map(re.escape, sorted(LANGUAGE_NAMES.keys(), key=len, reverse=True)))
        trimmed = re.sub(
            rf"\s+(?:to|into|in)\s+(?:{lang_pattern})\s*[.?!]*$",
            "",
            trimmed,
            flags=re.IGNORECASE,
        ).strip()
        w_short = (whisper_lang or "en").lower().split("-")[0]
        src_nllb = NLLB_LANGS.get(w_short, last_src_nllb or "eng_Latn")
        if trimmed:
            return json.dumps(
                {
                    "action": "translate",
                    "source_text": trimmed,
                    "src_nllb": src_nllb,
                    "tgt_nllb": NLLB_LANGS[tgt_short],
                    "tgt_short": tgt_short,
                    "tgt_label": LANGUAGE_LABELS.get(tgt_short, tgt_short),
                }
            )

    app_match = re.match(r"^\s*(?:open|launch|start)\s+(.+)$", lower)
    if app_match:
        return json.dumps({"action": "open_app", "app_query": app_match.group(1).strip()})

    if "status" in lower or "who are you" in lower:
        return json.dumps({"action": "chat", "reply": get_status_summary(), "reply_lang": "en"})

    return json.dumps(
        {
            "action": "chat",
            "reply": f"You said: {clean}. Say 'translate hello to Hindi' or 'open Wi-Fi'.",
            "reply_lang": "en",
        }
    )
