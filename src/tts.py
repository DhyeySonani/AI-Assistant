import os
import sys
import tempfile
import wave
import subprocess
import time
import threading
from pathlib import Path
from typing import Optional, Callable

from config import VOICE_DOWNLOADS, VOICES_DIR, PIPER_DIR
from audio import play_wav_sounddevice, speak_platform_native, stop_audio_playback

def find_piper_exe() -> Optional[Path]:
    """Recursively search PIPER_DIR for a platform-compatible Piper binary."""
    for path in PIPER_DIR.rglob("piper.exe"):
        if path.is_file():
            return path
    for path in PIPER_DIR.rglob("piper"):
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None

def ensure_voice_downloaded(lang_code: str) -> Optional[Path]:
    """Download the requested Piper voice model if it is missing offline."""
    if lang_code not in VOICE_DOWNLOADS:
        return None
    spec = VOICE_DOWNLOADS[lang_code]
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    all_exist = True
    for name in spec["local_names"]:
        if not (VOICES_DIR / name).exists():
            all_exist = False
            break
    if all_exist:
        return VOICES_DIR / spec["local_names"][0]

    print(f"Downloading {lang_code} Piper voice model from Hugging Face...")
    try:
        from huggingface_hub import hf_hub_download
        for remote, local in zip(spec["files"], spec["local_names"], strict=True):
            dest = VOICES_DIR / local
            dl_path = hf_hub_download(
                repo_id=spec["repo"],
                filename=remote,
                local_dir=VOICES_DIR,
                local_dir_use_symlinks=False,
            )
            downloaded = Path(dl_path)
            if downloaded.resolve() != dest.resolve():
                dest.write_bytes(downloaded.read_bytes())
        return VOICES_DIR / spec["local_names"][0]
    except Exception as e:
        print(f"Failed to auto-download voice: {e}", file=sys.stderr)
        return None

class CrossPlatformSpeaker:
    """Handles synthesized text playback using Piper or platform native fallbacks."""
    def __init__(self) -> None:
        self._piper_voice = None
        self._piper_voices = {}
        self._use_python_api = False
        self.piper_exe = find_piper_exe()
        self._init_backend()
        self._speak_lock = threading.Lock()
        self.is_playing = False
        self.last_play_time = 0.0
        self.interrupted = False
        self.allow_barge_in = False
        self.playback_start_time = 0.0
        self.current_proc = None
        self.on_speak_callback = None
        self.current_text = ""
        self.last_spoken_text = ""

    def interrupt(self) -> None:
        self.interrupted = True
        stop_audio_playback()
        if getattr(self, "current_proc", None) is not None:
            try:
                self.current_proc.terminate()
            except Exception:
                pass
            self.current_proc = None

    def preload(self, language: str = "en") -> None:
        """Preload Piper voice model and backend into RAM before playback."""
        try:
            voice_path = ensure_voice_downloaded(language)
            if voice_path and voice_path.exists():
                config_path = voice_path.with_suffix(voice_path.suffix + ".json")
                if self._use_python_api:
                    key = str(voice_path)
                    if key not in self._piper_voices:
                        self._piper_voices[key] = self._PiperVoice.load(key, config_path=str(config_path))
                    self._piper_voice = self._piper_voices[key]
                    self._current_voice_path = key
        except Exception:
            pass

    def _init_backend(self) -> None:
        try:
            from piper import PiperVoice
            self._PiperVoice = PiperVoice
            self._use_python_api = True
            print("Using piper-tts Python API.")
        except ImportError:
            self._use_python_api = False
            if self.piper_exe:
                print(f"Using Piper CLI: {self.piper_exe}")
            else:
                print("Piper not found. Native TTS fallback will be used.")

    def speak(self, text: str, language: str, on_start_playing=None, allow_barge_in: bool = False) -> None:
        clean_text = text.strip()
        if not clean_text:
            return

        # Suppress duplicate/overlapping "Processing..." speech
        if clean_text.lower().startswith("processing"):
            if self.is_playing:
                return
            if (time.time() - self.last_play_time) < 3.0 and self.last_spoken_text.lower().startswith("processing"):
                return

        with self._speak_lock:
            self.is_playing = True
            self.interrupted = False
            self.allow_barge_in = allow_barge_in
            self.playback_active = False
            self.consec_barge_in_frames = 0
            self.current_text = text
            self.last_spoken_text = text

            def wrapped_start():
                self.playback_active = True
                self.playback_start_time = time.time()
                if on_start_playing:
                    on_start_playing()
                if self.on_speak_callback:
                    self.on_speak_callback(text)

            try:
                voice_path = ensure_voice_downloaded(language)
                if voice_path and voice_path.exists():
                    config_path = voice_path.with_suffix(voice_path.suffix + ".json")
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                        wav_path = Path(tmp.name)
                    try:
                        if self._use_python_api:
                            key = str(voice_path)
                            if key not in self._piper_voices:
                                self._piper_voices[key] = self._PiperVoice.load(key, config_path=str(config_path))
                            self._piper_voice = self._piper_voices[key]
                            self._current_voice_path = key
                            with wave.open(str(wav_path), "wb") as wav_file:
                                self._piper_voice.synthesize_wav(text, wav_file)
                        elif self.piper_exe and self.piper_exe.exists():
                            subprocess.run(
                                [str(self.piper_exe), "--model", str(voice_path), "--output_file", str(wav_path)],
                                input=text.encode("utf-8"),
                                check=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        else:
                            raise FileNotFoundError("Piper TTS backend not fully configured.")

                        play_wav_sounddevice(wav_path, wrapped_start, lambda: self.interrupted)
                        return
                    except Exception as e:
                        print(f"Piper TTS failed: {e}. Falling back to native TTS...", file=sys.stderr)
                    finally:
                        try:
                            os.unlink(wav_path)
                        except Exception:
                            pass

                def _set_proc(p):
                    self.current_proc = p

                speak_platform_native(text, language, wrapped_start, lambda: self.interrupted, _set_proc)
            finally:
                self.is_playing = False
                self.playback_active = False
                self.current_text = ""
                self.last_spoken_text = text
                self.last_play_time = time.time()
