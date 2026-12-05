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

        if _ASSISTANT is None:
            _ASSISTANT = _AndroidAssistantShim()

        errors = []
        try:
            from database import init_db
            init_db()
        except Exception as exc:
            errors.append(f"db:{exc}")

        try:
            from web_ui import start_web_server
            start_web_server(port=8000)
        except Exception as exc:
            errors.append(f"web:{exc}")

        try:
            from file_transfer import start_file_server
            start_file_server(_ASSISTANT)
        except Exception as exc:
            errors.append(f"transfer:{exc}")

        try:
            from file_transfer.discovery import start_discovery_service
            start_discovery_service(_ASSISTANT)
        except Exception as exc:
            errors.append(f"discovery:{exc}")

        _STARTED = True
        return "started" if not errors else "started_partial:" + ";".join(errors)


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


def _normalize_sse_status(raw: str) -> str:
    low = (raw or "").lower()
    if any(k in low for k in ("speaking",)):
        return "speaking"
    if any(k in low for k in ("thinking", "translating", "processing", "loading")):
        return "thinking"
    if any(k in low for k in ("muted", "paused", "missing", "error", "required", "stopped")):
        return "paused"
    if any(k in low for k in ("listening", "awake", "ready", "standby")):
        return "listening"
    return "idle"


def publish_event(category: str, text: str) -> None:
    """Forward offline Kotlin voice/translation events into the local Web UI SSE feed."""
    try:
        from web_ui import broadcast_event

        if category == "status":
            broadcast_event("status", {"status": _normalize_sse_status(text), "detail": text})
        else:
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

    tgt_short = None
    source_text = clean
    clean_lower = clean.lower()
    sorted_lang_names = sorted(LANGUAGE_NAMES.keys(), key=len, reverse=True)
    for prep in ("to ", "into ", "in "):
        for lang_name in sorted_lang_names:
            pattern = prep + lang_name
            if pattern in clean_lower:
                tgt_short = LANGUAGE_NAMES[lang_name]
                idx = clean_lower.find(pattern)
                source_text = (clean[:idx] + " " + clean[idx + len(pattern):]).strip()
                break
        if tgt_short:
            break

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
        ).strip().strip("\"'“”‘’")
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

    unlock_match = re.match(r"^\s*(?:unlock|wake\s+and\s+unlock)\s+(.+)$", lower)
    if unlock_match:
        raw_target = unlock_match.group(1).strip()
        tx_filter = None
        for tx_kw in ("usb", "wifi", "wi-fi", "hotspot", "bluetooth"):
            if f"via {tx_kw}" in raw_target or f"over {tx_kw}" in raw_target:
                tx_filter = "wifi" if tx_kw in ("wi-fi", "hotspot") else tx_kw
                raw_target = re.sub(rf"\b(?:via|over|on|using)\s+{re.escape(tx_kw)}\b", "", raw_target).strip()
                break
        try:
            from device_manager import get_device_manager
            mgr = get_device_manager()
            results = mgr.unlock_device(target=raw_target or "all", transport_filter=tx_filter)
            if results and any(r.success for r in results):
                summary = "; ".join(r.message for r in results if r.success)
                return json.dumps({"action": "chat", "reply": summary, "reply_lang": "en"})
            summary = "; ".join(r.message for r in results) if results else f"Could not unlock {raw_target}."
            return json.dumps({"action": "chat", "reply": summary, "reply_lang": "en"})
        except Exception as exc:
            return json.dumps({"action": "chat", "reply": f"Unlock failed: {exc}", "reply_lang": "en"})

    app_match = re.match(r"^\s*(?:open|launch|start)\s+(.+)$", lower)
    if app_match:
        return json.dumps({"action": "open_app", "app_query": app_match.group(1).strip()})

    if any(k in lower for k in ("time", "what time", "clock")):
        import datetime
        now_str = datetime.datetime.now().strftime("%I:%M %p").lstrip("0")
        return json.dumps({"action": "chat", "reply": f"The current time is {now_str}.", "reply_lang": "en"})

    if any(k in lower for k in ("date", "today", "what day")):
        import datetime
        today_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
        return json.dumps({"action": "chat", "reply": f"Today is {today_str}.", "reply_lang": "en"})

    if lower in {"hi", "hello", "hey", "good morning", "good evening", "good afternoon"}:
        return json.dumps(
            {
                "action": "chat",
                "reply": "Hello! I am running offline on your device. Ask me the time, open an app, or say 'translate hello to Hindi'.",
                "reply_lang": "en",
            }
        )

    if "status" in lower or "who are you" in lower or "help" in lower:
        return json.dumps({"action": "chat", "reply": get_status_summary(), "reply_lang": "en"})

    return json.dumps(
        {
            "action": "chat",
            "reply": f"Heard: \"{clean}\". Try saying 'translate good morning to Hindi', 'what time is it', or 'open Settings'.",
            "reply_lang": "en",
        }
    )
