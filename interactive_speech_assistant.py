"""
Interactive Cross-Platform Multilingual Voice Assistant.

Workflow:
1. Listen continuously to microphone input.
2. Use Voice Activity Detection (VAD) to detect user speech.
3. Show real-time streaming draft transcriptions as they speak.
4. Transcribe final speech and detect language via a hybrid ensemble.
5. Print language, confidence, and transcription.
6. Route to commands (app launcher, search, time) or translation parser.
7. Repeat indefinitely.
"""

from __future__ import annotations

import os
import sys

# Ensure Windows console popups are suppressed for all child processes before any imports run
_SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC_DIR) and _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
try:
    import platform_utils  # noqa: F401
except Exception:
    pass

import time
import queue
import threading
import re
import numpy as np
try:
    import sounddevice as sd
except Exception:
    sd = None  # type: ignore[assignment]
try:
    import torch
    # Limit PyTorch to 1 thread to prevent model executions from freezing CPU
    torch.set_num_threads(1)
except Exception:
    torch = None  # type: ignore[assignment]

# Suppress symlink cache warnings and logs
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
import warnings
warnings.filterwarnings("ignore")
# Suppress specific transformers generation_config / logits processor warnings
warnings.filterwarnings("ignore", message=".*generation_config.*default values have been modified.*")
warnings.filterwarnings("ignore", message=".*A custom logits processor.*has been passed.*")
warnings.filterwarnings("ignore", message=".*chunk_length_s.*experimental.*")

import logging
logging.getLogger().setLevel(logging.ERROR)
logging.getLogger("transformers").setLevel(logging.ERROR)
logging.getLogger("transformers.generation").setLevel(logging.ERROR)
logging.getLogger("transformers.generation.utils").setLevel(logging.ERROR)
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)

# Use the official transformers verbosity API — this is the most reliable way
# to silence generation_config / SuppressTokensLogitsProcessor warnings
try:
    import transformers as _transformers
    _transformers.logging.set_verbosity_error()
except Exception:
    pass

# Force UTF-8 encoding for stdout/stderr to prevent encoding issues on Windows
try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent / "src"))

# Initialize process tree guardian (Windows Job Object + signals + atexit child cleanup)
try:
    from process_tree import init_process_tree_guardian
    init_process_tree_guardian()
except Exception:
    pass

# ---------------------------------------------------------------------------
# Silent mode for Desktop Qt overlay; preserve console in explicit --text/--headless CLI mode
# ---------------------------------------------------------------------------
import os
import io
import logging as _logging

_CLI_VERBOSE = any(flag in sys.argv for flag in ("--text", "--headless"))
if not _CLI_VERBOSE:
    try:
        _null_out = open(os.devnull, "w", encoding="utf-8", errors="replace")
        sys.stdout = _null_out
        sys.stderr = _null_out
        _logging.getLogger().handlers = []
        _logging.getLogger().addHandler(_logging.NullHandler())
        _logging.getLogger().setLevel(_logging.CRITICAL)
    except Exception:
        pass

# Delete legacy assistant.log and conversation_history.jsonl if present
for _stale in [Path(__file__).resolve().parent / "assistant.log", Path(__file__).resolve().parent / "conversation_history.jsonl"]:
    try:
        if _stale.exists():
            _stale.unlink()
    except Exception:
        pass

from config import (
    ROOT, SAMPLE_RATE, AUDIO_BLOCK_SAMPLES, LANGUAGE_LABELS, NLLB_LANGS, WAKE_WORDS
)
from audio import (
    play_beep, SileroSegmentCollector, get_last_beep_time, ensure_microphone_unmuted
)
from asr import (
    detect_hardware, get_default_input_device, WhisperEngine, detect_language_hybrid, preprocess_audio
)
from translation import (
    OfflineTranslator
)
from tts import (
    CrossPlatformSpeaker
)
from commands import (
    is_exit_command, handle_command, handle_translation_request, map_phonetic_text
)
from database import init_db, log_to_db
from memory_watchdog import start_memory_watchdog, stop_memory_watchdog

class SpeechAssistant:
    def __init__(self, model_size: str = "small", use_nllb: bool = True, device: str = "auto") -> None:
        self.torch_device, _, _ = detect_hardware()

        self.vad = SileroSegmentCollector()
        cpu_cnt = os.cpu_count() or 4
        self.whisper = WhisperEngine(model_size=model_size, device=device, cpu_threads=max(2, min(4, cpu_cnt // 2)))
        self.translator = OfflineTranslator(device=self.torch_device, use_nllb=use_nllb)
        self.speaker = CrossPlatformSpeaker()

        self.audio_q: queue.Queue[np.ndarray] = queue.Queue()
        self.translations: dict[str, str] = {}
        self.translation_lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self.draft_transcribing = False
        self.wake_word_activated = False

        # NLLB preloading on startup is disabled to prevent background threads from locking GIL and freezing CPU.
        # NLLB will be loaded on-demand when first requested.
        self.input_paused = False

        # Start memory watchdog — silently kills low-priority processes when RAM > 90% without notifying user
        start_memory_watchdog(notify_callback=None)

        try:
            from file_transfer import start_file_server
            from file_transfer.discovery import start_discovery_service
            start_file_server(self)
            start_discovery_service(self)
        except Exception:
            pass

    def preload_models(self) -> None:
        """Preload Whisper ASR, Speech/TTS, and Text/Translation models before going online."""
        # 1. Preload Whisper ASR Model and warm it up
        try:
            self.whisper._ensure_loaded()
            dummy_audio = (np.random.randn(16000).astype(np.float32) * 0.05)
            self.whisper.transcribe(dummy_audio, is_wake_word=True)
        except Exception:
            pass

        # 2. Preload Speech Model (Piper TTS)
        try:
            self.speaker.preload("en")
        except Exception:
            pass

        # 3. Preload Text/Translation Model (NLLB / Argos)
        try:
            if hasattr(self.translator, "nllb") and self.translator.nllb is not None:
                self.translator.nllb._ensure_loaded()
        except Exception:
            pass

    def display_output(self, text: str) -> None:
        """Update the overlay UI and web UI; never prints to console."""
        if getattr(self, "wake_word_activated", False):
            try:
                from web_ui import broadcast_event
                broadcast_event("text", {"category": "system", "text": text})
            except Exception:
                pass
            if hasattr(self, "signals"):
                self.signals.text_updated.emit("system", text)
                self.signals.show_requested.emit()

    def update_draft_transcription(self) -> None:
        """Transcribe accumulated live speaking buffer and print draft representation during active sessions."""
        # Only perform real-time draft transcription during active sessions to conserve CPU/ASR bandwidth
        if not getattr(self, "wake_word_activated", False) and not getattr(self, "active_session", False):
            return

        if self.vad._in_speech and not self.draft_transcribing:
            current_len = sum(len(f) for f in self.vad._speech_buffer)
            if current_len >= 8000:
                audio_draft = np.concatenate(self.vad._speech_buffer)
                self.draft_transcribing = True
                
                def run_draft():
                    try:
                       processed = preprocess_audio(audio_draft)
                       text, whisper_lang, prob = self.whisper.transcribe(processed, is_draft=True)
                       if text:
                           is_echo = self.is_speaker_echo(text)
                           if not is_echo:
                               if getattr(self.speaker, "is_playing", False):
                                   self.speaker.interrupt()
                               try:
                                   from web_ui import broadcast_event
                                   broadcast_event("draft", {"text": text})
                               except Exception:
                                   pass
                    except Exception:
                        pass
                    finally:
                        self.draft_transcribing = False

                threading.Thread(target=run_draft, daemon=True).start()

    def get_translation(self, text: str, src_lang: str, tgt_lang: str) -> str:
        """Retrieve pre-translated text, fallback to immediate translation."""
        with self.translation_lock:
            if tgt_lang in self.translations:
                return self.translations[tgt_lang]

        translated = self.translator.translate(text, src_lang, tgt_lang)
        with self.translation_lock:
            self.translations[tgt_lang] = translated
        return translated

    def capture_utterance(self, timeout: Optional[float] = None, stop_event: Optional[threading.Event] = None, clear_queue: bool = False) -> np.ndarray:
        with self._capture_lock:
            # Clear stale audio frames only when explicitly requested (e.g. fresh idle loop)
            if clear_queue:
                while not self.audio_q.empty():
                    try:
                        self.audio_q.get_nowait()
                    except queue.Empty:
                        break

            self.vad._speech_buffer = []
            self.vad._in_speech = False
            self.vad._silence_samples = 0
            last_draft_time = 0.0
            start_time = time.time()

            while True:
                if stop_event is not None and stop_event.is_set():
                    return np.array([], dtype=np.float32)

                # Main idle speech loop yields immediately so incoming transfer voice prompts don't race VAD
                if stop_event is None and getattr(self, "incoming_prompt_active", False):
                    return np.array([], dtype=np.float32)

                if timeout is not None and (time.time() - start_time) > timeout:
                    raise TimeoutError("Utterance capture timed out.")

                try:
                    chunk = self.audio_q.get(timeout=0.05)
                except queue.Empty:
                    chunk = None

                if chunk is not None:
                    segment = self.vad.feed(chunk)
                    if segment is not None:
                        return segment

                if self.vad._in_speech:
                    now = time.time()
                    if now - last_draft_time > 0.35:
                        last_draft_time = now
                        self.update_draft_transcription()

    def is_speaker_echo(self, transcribed: str, reference_text: Optional[str] = None) -> bool:
        """Acoustic Echo Cancellation / Self-Voice Suppression:
        Checks if transcribed audio is actually the assistant's own speaker output
        leaking into the microphone, allowing full-duplex simultaneous mic and speaker operation."""
        if not transcribed or not transcribed.strip():
            return False

        # If speaker is NOT playing and hasn't played in the last 1.2s, it cannot be speaker echo
        is_playing = getattr(self.speaker, "is_playing", False)
        last_play_time = getattr(self.speaker, "last_play_time", 0.0)
        time_since_last_play = time.time() - last_play_time

        if not is_playing and time_since_last_play > 1.2:
            return False

        ref = reference_text or getattr(self.speaker, "current_text", "") or getattr(self.speaker, "last_spoken_text", "")
        if not ref:
            return False

        t_clean = re.sub(r"[^\w\s]", "", transcribed.lower()).strip()
        r_clean = re.sub(r"[^\w\s]", "", ref.lower()).strip()
        if not t_clean or not r_clean:
            return False

        # Direct exact match
        if t_clean == r_clean:
            return True

        t_words = t_clean.split()
        r_words = r_clean.split()
        r_words_set = set(r_words)

        # 1. Intentional user barge-in / control keywords
        control_keywords = {
            "stop", "cancel", "pause", "wait", "quiet", "halt", "shut up", "exit",
            "silence", "jarvis", "hey", "assistant", "nevermind", "never mind",
            "connect", "pair", "disconnect", "open", "close", "unlock", "lock",
            "turn", "switch", "scan", "list", "show", "what", "how", "who", "where", "why"
        }
        # If the user spoke a control keyword that was NOT part of what the assistant was saying:
        new_controls = [w for w in t_words if w in control_keywords and w not in r_words_set]
        if new_controls:
            return False

        # 2. Direct substring match: transcribed phrase is directly within reference text
        if t_clean in r_clean:
            return True

        # 3. Content word overlap (ignoring common stopwords)
        stopwords = {
            "to", "in", "on", "at", "by", "for", "with", "about", "against", "between",
            "into", "through", "during", "before", "after", "above", "below", "from",
            "up", "down", "the", "a", "an", "and", "or", "but", "is", "are", "was",
            "were", "be", "been", "being", "have", "has", "had", "do", "does", "did",
            "this", "that", "these", "those", "it", "its", "of", "as", "if"
        }
        t_content = [w for w in t_words if w not in stopwords]
        if not t_content:
            # Only stopwords transcribed while speaker is active -> likely residual echo fragments
            return True

        content_matches = [w for w in t_content if w in r_words_set]
        content_ratio = len(content_matches) / len(t_content)

        # If >= 60% of content words match the assistant's speech, it is echo
        if content_ratio >= 0.6:
            return True

        # Overall word overlap fallback
        total_matches = [w for w in t_words if w in r_words_set]
        if len(total_matches) / len(t_words) >= 0.7:
            return True

        return False

    def request_credential(self, device_id: str, device_name: str, timeout: float = 60.0) -> Optional[str]:
        """Prompt user for PIN/Password using simultaneous Full-Duplex Voice and GUI methods."""
        cred_holder = {"secret": None, "done": False}
        done_event = threading.Event()

        def on_gui_submit(secret: str):
            if getattr(self.speaker, "is_playing", False):
                self.speaker.interrupt()
            cred_holder["secret"] = secret
            cred_holder["done"] = True
            done_event.set()

        def on_gui_cancel():
            if getattr(self.speaker, "is_playing", False):
                self.speaker.interrupt()
            cred_holder["secret"] = None
            cred_holder["done"] = True
            done_event.set()

        # 1. Trigger GUI prompt card in overlay
        if hasattr(self, "signals"):
            self.signals.credential_prompt_requested.emit(device_id, device_name, on_gui_submit, on_gui_cancel)

        # 2. Inform user by voice to enter PIN/password on screen (no voice input taken for credentials)
        prompt_phrase = f"Please enter the PIN or password on the screen to unlock {device_name}."
        def _speak_prompt():
            self.speaker.speak(prompt_phrase, "en")
        threading.Thread(target=_speak_prompt, daemon=True).start()

        # 3. Wait strictly for GUI submission (do not take voice PIN/password input at all)
        done_event.wait(timeout=timeout)

        # Clear any buffered microphone audio recorded while user was typing
        while not self.audio_q.empty():
            try:
                self.audio_q.get_nowait()
            except Exception:
                break

        if cred_holder["secret"]:
            threading.Thread(target=lambda: self.speaker.speak("Processing...", "en"), daemon=True).start()

        # 4. Clean up GUI prompt card
        if hasattr(self, "signals"):
            self.signals.credential_prompt_cleared.emit()

        return cred_holder["secret"]

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Interactive voice assistant")
    parser.add_argument(
        "--model",
        default="medium",
        choices=["tiny", "base", "small", "medium", "large-v3"],
        help="Whisper model size (default: medium)"
    )
    parser.add_argument(
        "--device",
        default="auto",
        choices=["auto", "cpu", "gpu", "dml"],
        help="Device to run Whisper ASR on (default: auto - auto-detects CUDA/DirectML GPU or CPU with all cores)"
    )
    parser.add_argument(
        "--no-nllb",
        action="store_true",
        help="Disable NLLB fallback translator to save CPU/RAM"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without Qt desktop overlay (Web UI at port 8000; ideal for iOS, Android, SSH, headless Linux)"
    )
    parser.add_argument(
        "--text",
        action="store_true",
        help="Run interactive text command loop in console alongside Web UI (fallback when no microphone)"
    )
    parser.add_argument(
        "--install-autostart",
        action="store_true",
        help="Install OS boot/login autostart entry for the current platform and exit"
    )
    parser.add_argument(
        "--uninstall-autostart",
        action="store_true",
        help="Remove OS boot/login autostart entry for the current platform and exit"
    )
    args = parser.parse_args()

    if args.install_autostart or args.uninstall_autostart:
        from power_and_lifecycle import install_autostart, uninstall_autostart
        ok, msg = install_autostart() if args.install_autostart else uninstall_autostart()
        print(msg)
        sys.exit(0 if ok else 1)

    # Keep background processing/audio/servers active when display turns off or idle sleep starts
    try:
        from power_and_lifecycle import (
            keep_system_awake_in_background,
            start_desktop_restart_hotkey,
            stop_desktop_restart_hotkey,
            trigger_clean_restart,
        )
        keep_system_awake_in_background(True)
    except Exception:
        keep_system_awake_in_background = None  # type: ignore[assignment]
        start_desktop_restart_hotkey = None  # type: ignore[assignment]
        stop_desktop_restart_hotkey = None  # type: ignore[assignment]
        trigger_clean_restart = None  # type: ignore[assignment]

    # Start Web Server and print access details
    try:
        from web_ui import start_web_server
        start_web_server(port=8000)
    except Exception:
        pass

    assistant = SpeechAssistant(model_size=args.model, use_nllb=not args.no_nllb, device=args.device)

    # Initialize SQLite database
    init_db()

    from platform_utils import supports_desktop_qt, get_os_profile
    _os_profile = get_os_profile()

    # Configure PySide6 and Chromium flags - enable GPU rasterization, zero-copy, and hardware acceleration
    if not args.headless and not args.text and supports_desktop_qt(_os_profile):
        sys.argv.extend([
            "--enable-gpu-rasterization",
            "--enable-zero-copy",
            "--ignore-gpu-blocklist",
            "--enable-hardware-overlays",
            "--disable-webgpu",
            "--log-level=3",
            "--silent-debugger-extension-api"
        ])

    # Initialize PySide6 QApplication and Overlay UI with graceful cross-platform headless fallback
    app = None
    overlay = None
    has_qt_gui = False

    if not args.headless and not args.text and supports_desktop_qt(_os_profile):
        try:
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--disable-features=WebGPU --log-level=3"
            from PySide6.QtCore import Qt, QCoreApplication
            from PySide6.QtGui import QSurfaceFormat
            from PySide6.QtWidgets import QApplication
            from overlay_ui import SpeechAssistantOverlay

            app = QApplication(sys.argv)
            app.setQuitOnLastWindowClosed(False)
            overlay = SpeechAssistantOverlay()

            # Wire graceful application quit hook
            def on_app_quit():
                assistant.shutdown_flag = True
                try:
                    from file_transfer import stop_file_server
                    from file_transfer.discovery import stop_discovery_service
                    stop_file_server()
                    stop_discovery_service()
                except Exception:
                    pass
                try:
                    from memory_watchdog import stop_memory_watchdog
                    stop_memory_watchdog()
                except Exception:
                    pass
            app.aboutToQuit.connect(on_app_quit)

            # Wire show/hide requested signals and keep OS Bluetooth receiver handoff synced with active/offline state
            def on_show_requested():
                overlay.show_overlay()
                try:
                    from file_transfer import is_custom_bluetooth_receiver_active, set_custom_bluetooth_receiver_active
                    if not is_custom_bluetooth_receiver_active():
                        set_custom_bluetooth_receiver_active(True)
                except Exception:
                    pass
            overlay.signals.show_requested.connect(on_show_requested)
            overlay.signals.hide_requested.connect(overlay.hide_overlay)

            # Wire UI mic toggle button to assistant pause state
            def on_mic_toggle():
                assistant.input_paused = not overlay.mic_active
            overlay.signals.mic_toggle_requested.connect(on_mic_toggle)

            # Wire UI close request to reset activation state, hide GUI, and fall back BT receiving to OS
            def on_close_requested():
                assistant.wake_word_activated = False
                overlay.hide_overlay()
                try:
                    from file_transfer import set_custom_bluetooth_receiver_active
                    set_custom_bluetooth_receiver_active(False)
                except Exception:
                    pass
                try:
                    from web_ui import broadcast_event
                    broadcast_event("status", {"status": "offline"})
                except Exception:
                    pass
            overlay.signals.close_requested.connect(on_close_requested)

            # In-window Qt fallback shortcut (Alt+A) alongside OS-wide hotkey supervisor
            try:
                from PySide6.QtGui import QKeySequence, QShortcut
                if trigger_clean_restart is not None:
                    restart_sc = QShortcut(QKeySequence("Alt+A"), overlay)
                    restart_sc.activated.connect(lambda: trigger_clean_restart(assistant))
            except Exception:
                pass

            signals_hub = overlay.signals
            has_qt_gui = True
        except Exception:
            has_qt_gui = False

    if not has_qt_gui:
        # Cross-Platform Headless / Mobile fallback (Android Termux, iOS shell, Headless Linux Server)
        class HeadlessSignal:
            def emit(self, *args, **kwargs):
                pass
            def connect(self, *args, **kwargs):
                pass
        class HeadlessSignals:
            show_requested = HeadlessSignal()
            hide_requested = HeadlessSignal()
            status_changed = HeadlessSignal()
            credential_prompt_requested = HeadlessSignal()
            credential_prompt_cleared = HeadlessSignal()
            mtp_browser_requested = HeadlessSignal()
            wifi_share_requested = HeadlessSignal()
            wifi_share_status_updated = HeadlessSignal()
            wifi_share_cleared = HeadlessSignal()
            save_incoming_files_requested = HeadlessSignal()
            pick_save_folder_requested = HeadlessSignal()
            pick_files_for_send_requested = HeadlessSignal()
            incoming_transfer_prompt_requested = HeadlessSignal()
            incoming_transfer_prompt_cleared = HeadlessSignal()
            transfer_progress_started = HeadlessSignal()
            transfer_progress_updated = HeadlessSignal()
            transfer_progress_finished = HeadlessSignal()
            close_requested = HeadlessSignal()
            mic_toggle_requested = HeadlessSignal()
            text_received = HeadlessSignal()
            search_result_received = HeadlessSignal()

        class HeadlessOverlay:
            def __init__(self):
                self.signals = HeadlessSignals()
                self.mic_active = True

        overlay = HeadlessOverlay()
        signals_hub = overlay.signals

    # Attach signals to the assistant object for global reference
    assistant.signals = signals_hub
    assistant.shutdown_flag = False

    # Hook TTS speak callback to update overlay state (glowing green dot) without changing screen text
    def on_speak(text):
        signals_hub.status_changed.emit("speaking")
        try:
            from web_ui import broadcast_event
            broadcast_event("status", {"status": "speaking"})
        except Exception:
            pass
    assistant.speaker.on_speak_callback = on_speak

    stream_start_info = {"time": 0.0}

    def audio_callback(indata, frames, time_info, status) -> None:
        # Check if assistant input is paused
        if getattr(assistant, "input_paused", False):
            return

        # Ignore startup transients / pre-roll buffer residue
        if (time.time() - stream_start_info["time"]) < 0.2:
            return

        # Never drop microphone frames - queue continuously so speech is never lost
        assistant.audio_q.put(indata.copy())

    def run_speech_loop():
        # Set up wake word regex matching
        wake_words_escaped = "|".join(re.escape(w) for w in WAKE_WORDS)
        wake_word_pattern = re.compile(rf"\b({wake_words_escaped})\b", re.IGNORECASE)

        active_session = False
        active_session_expiry = 0.0

        # Preload Whisper ASR, Speech TTS, and Text models BEFORE announcing online
        assistant.preload_models()

        # Show GUI overlay ONLY AFTER all models are fully loaded and warm
        overlay.signals.show_requested.emit()

        # Play startup greeting and wait for the room echo and audio driver buffers to clear
        startup_greeting = "Jarvis is online and listening."
        assistant.speaker.speak(startup_greeting, "en")
        time.sleep(0.8)

        while not getattr(assistant, "shutdown_flag", False):
            if sd is None:
                time.sleep(3)
                continue
            try:
                # Ensure hardware microphone endpoint is unmuted and at optimal recording level
                ensure_microphone_unmuted()

                device_idx = get_default_input_device()
                if device_idx is None or device_idx < 0:
                    time.sleep(3)
                    continue

                with sd.InputStream(
                    device=device_idx,
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=AUDIO_BLOCK_SAMPLES,
                    callback=audio_callback,
                ) as stream:
                    assistant.input_stream = stream
                    stream_start_info["time"] = time.time()
                    
                    while not getattr(assistant, "shutdown_flag", False):
                        if getattr(assistant, "input_paused", False) or getattr(assistant, "incoming_prompt_active", False):
                            time.sleep(0.1)
                            continue

                        # Check active session expiry
                        if active_session and time.time() > active_session_expiry:
                            active_session = False
                            assistant.active_session = False
                            assistant.wake_word_activated = False
                            overlay.signals.status_changed.emit("listening")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "listening"})
                            except Exception:
                                pass

                        play_beep()
                        audio = assistant.capture_utterance(clear_queue=True)
                        if getattr(assistant, "incoming_prompt_active", False):
                            continue

                        # Instant amplitude gate to skip completely flatline buffers
                        if np.max(np.abs(audio)) < 1e-5:
                            continue

                        # Change overlay state to thinking
                        if active_session:
                            overlay.signals.status_changed.emit("thinking")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "thinking"})
                            except Exception:
                                pass

                        audio = preprocess_audio(audio)
                        raw_text, whisper_lang, prob = assistant.whisper.transcribe(audio, is_wake_word=not active_session)
                        if not raw_text.strip():
                            overlay.signals.status_changed.emit("listening")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "listening"})
                            except Exception:
                                pass
                            continue

                        # Full-duplex Acoustic Echo Suppression: Ignore if Whisper transcribed the assistant's own speaker output
                        if assistant.is_speaker_echo(raw_text):
                            continue
                        if any(sp in raw_text.lower() for sp in ["processing", "jarvis is online and listening"]):
                            continue

                        # User spoke a genuine command while speaker is playing - interrupt speaker
                        clean_interrupt_probe = re.sub(r"[^\w\s]", "", raw_text.lower()).strip()
                        if (
                            getattr(assistant.speaker, "is_playing", False)
                            and len(clean_interrupt_probe) >= 3
                            and clean_interrupt_probe not in {"you", "the", "uh", "um", "oh", "ah", "hmm", "mm"}
                        ):
                            assistant.speaker.interrupt()

                        # Broadcast user transcription to Web GUI
                        try:
                            from web_ui import broadcast_event
                            broadcast_event("text", {"category": "user", "text": raw_text})
                        except Exception:
                            pass

                        # Check for wake word matching using mapped phonetic text to catch mishearings
                        mapped_text = map_phonetic_text(raw_text)
                        wake_word_match = wake_word_pattern.search(mapped_text)

                        # Set activation state if wake word matched
                        if wake_word_match:
                            assistant.wake_word_activated = True
                            active_session = True

                        if not active_session and not wake_word_match:
                            overlay.signals.status_changed.emit("listening")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "listening"})
                            except Exception:
                                pass
                            continue

                        # Ensemble language verification (only needed for active sessions)
                        detected_lang, confidence = detect_language_hybrid(raw_text, whisper_lang, prob)
                        if confidence < 0.35 and not wake_word_match:
                            overlay.signals.status_changed.emit("listening")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "listening"})
                            except Exception:
                                pass
                            continue

                        if detected_lang not in NLLB_LANGS:
                            detected_lang = "en"

                        # Wake word detected or active session: Activate/Show the overlay UI
                        overlay.signals.show_requested.emit()
                        overlay.signals.status_changed.emit("thinking")
                        try:
                            from web_ui import broadcast_event
                            broadcast_event("status", {"status": "thinking"})
                        except Exception:
                            pass

                        # Extract the command text by stripping out the wake word if matched
                        command_text = mapped_text
                        if wake_word_match:
                            command_text = wake_word_pattern.sub("", mapped_text).strip()
                            command_text = re.sub(r"^[^\w]+|[^\w]+$", "", command_text).strip()
                        command_text = re.sub(
                            r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*",
                            "",
                            command_text,
                            flags=re.IGNORECASE
                        ).strip()
                        command_text = re.sub(
                            r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|i\s+want\s+(?:you\s+)?to\s+|just\s+|now\s+)+",
                            "",
                            command_text,
                            flags=re.IGNORECASE
                        ).strip()

                        # If user just said the wake word without a command
                        if not command_text:
                            assistant.speaker.speak("Yes?", "en")
                            active_session = True
                            assistant.active_session = True
                            active_session_expiry = time.time() + 10.0  # 10 seconds listening window for follow-up command
                            overlay.signals.status_changed.emit("listening")
                            try:
                                from web_ui import broadcast_event
                                broadcast_event("status", {"status": "listening"})
                            except Exception:
                                pass
                            continue

                        # Log execution start in SQLite database
                        log_to_db(
                            input_text=raw_text,
                            detected_lang=detected_lang,
                            confidence=confidence,
                            intent="command_routing",
                            output_text="",
                            status="pending"
                        )

                        if is_exit_command(command_text):
                            msg = "Exiting. Goodbye!"
                            assistant.speaker.speak(msg, "en")
                            log_to_db(raw_text, detected_lang, confidence, "exit", msg, "success")
                            
                            # Clean up audio streams and background servers
                            if hasattr(assistant, "input_stream"):
                                try:
                                    assistant.input_stream.stop()
                                    assistant.input_stream.close()
                                except Exception:
                                    pass
                            try:
                                from file_transfer import stop_file_server
                                from file_transfer.discovery import stop_discovery_service
                                stop_file_server()
                                stop_discovery_service()
                            except Exception:
                                pass
                            stop_memory_watchdog()
                            os._exit(0)

                        # Filter out fillers, echoes, and ambient noise before announcing "Processing..."
                        ignored_fillers = {
                            "thank you", "thanks", "wow", "ok", "okay", "yes", "no", "ah", "oh", "yeah", 
                            "please", "thank you very much", "well", "um", "uh", "sure", "fine", "cool", 
                            "perfect", "awesome", "great", "good", "bye", "bop bop bop bop", "bop bop bop",
                            "processing", "process", "you", "i", "the", "a", "an", "it", "so"
                        }
                        clean_cmd = re.sub(r"[^\w\s]", "", command_text.lower()).strip()
                        if not clean_cmd or clean_cmd in ignored_fillers or len(clean_cmd) < 3:
                            # Do not announce processing or extend active session on noise/filler words
                            overlay.signals.status_changed.emit("listening")
                            continue

                        # Inform user immediately that a real command was received (voice only, not on GUI)
                        if not getattr(assistant.speaker, "is_playing", False):
                            threading.Thread(target=lambda: assistant.speaker.speak("Processing...", "en"), daemon=True).start()

                        # Route the extracted command
                        is_translation = any(kw in command_text.lower() for kw in ["translate", "ranslate", "translat", "convert", "conver", "अनुवाद", "ભાષાંતર"])
                        if is_translation:
                            handle_translation_request(command_text, detected_lang, assistant)
                        else:
                            matched = handle_command(command_text, assistant, detected_lang)
                            if not matched and detected_lang != "en":
                                eng_text, _, _ = assistant.whisper.transcribe(audio, language="en")
                                if eng_text.strip():
                                    clean_fallback = re.sub(r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*", "", eng_text, flags=re.IGNORECASE).strip()
                                    clean_fallback = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|just\s+|now\s+)+", "", clean_fallback, flags=re.IGNORECASE).strip()
                                    matched_eng = handle_command(clean_fallback, assistant, "en")
                                    if not matched_eng:
                                        assistant.speaker.speak(f"Sorry, I didn't understand that command.", "en")
                            elif not matched:
                                assistant.speaker.speak(f"Sorry, I didn't understand that command.", "en")

                        # Drain audio queue to discard any residual speaker output / room reverberation
                        while not assistant.audio_q.empty():
                            try:
                                assistant.audio_q.get_nowait()
                            except Exception:
                                break

                        # Maintain active conversational session for 6 seconds for follow-up commands
                        active_session = True
                        assistant.active_session = True
                        assistant.wake_word_activated = True
                        active_session_expiry = time.time() + 6.0
                        overlay.signals.status_changed.emit("listening")
                        try:
                            from web_ui import broadcast_event
                            broadcast_event("status", {"status": "listening"})
                        except Exception:
                            pass

            except Exception:
                time.sleep(3)

    # Start OS-wide Alt+A global restart hotkey on desktop OSes when not wrapped by supervisor
    if start_desktop_restart_hotkey is not None and trigger_clean_restart is not None:
        try:
            start_desktop_restart_hotkey(lambda: trigger_clean_restart(assistant))
        except Exception:
            pass

    # Start voice loop only when sounddevice and --text-only isn't requested
    if sd is not None and not args.text:
        assistant_thread = threading.Thread(target=run_speech_loop, daemon=True)
        assistant_thread.start()
    else:
        assistant_thread = None

    # Enter main thread's Qt event loop or cross-platform CLI/Web UI fallback (iOS, Android, ChromeOS/Linux headless)
    if app is not None:
        exit_code = app.exec()
        assistant.shutdown_flag = True
        try:
            from file_transfer import stop_file_server
            from file_transfer.discovery import stop_discovery_service
            stop_file_server()
            stop_discovery_service()
        except Exception:
            pass
        try:
            if assistant_thread is not None:
                assistant_thread.join(timeout=1.0)
        except Exception:
            pass
        sys.exit(exit_code)
    else:
        try:
            if args.text or sd is None:
                assistant.wake_word_activated = True
                while not getattr(assistant, "shutdown_flag", False):
                    try:
                        raw_cmd = input("Assistant> ").strip()
                    except EOFError:
                        time.sleep(1.0)
                        continue
                    if not raw_cmd:
                        continue
                    if is_exit_command(raw_cmd):
                        assistant.shutdown_flag = True
                        break
                    if not handle_command(raw_cmd, assistant, "en"):
                        handle_translation_request(raw_cmd, "en", assistant)
            else:
                while not getattr(assistant, "shutdown_flag", False):
                    time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                from file_transfer import stop_file_server
                from file_transfer.discovery import stop_discovery_service
                stop_file_server()
                stop_discovery_service()
            except Exception:
                pass
            stop_memory_watchdog()
            os._exit(0)

if __name__ == "__main__":
    main()
