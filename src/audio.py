import os
import sys
import time
import queue
import wave
import threading
import subprocess
from typing import Optional
import numpy as np
try:
    import sounddevice as sd
except Exception:
    sd = None  # type: ignore[assignment]
try:
    import torch
except Exception:
    torch = None  # type: ignore[assignment]

from config import SAMPLE_RATE, VAD_CHUNK_SAMPLES, PRE_ROLL_MS, ENABLE_BEEP
from platform_utils import get_os_profile, is_termux

_SD_PLAYBACK_LOCK = threading.RLock()
_SD_ACTIVE_STOP_EVENT: Optional[threading.Event] = None


def stop_audio_playback() -> None:
    """Safely signal active OutputStream playback to stop without racing PortAudio C state."""
    global _SD_ACTIVE_STOP_EVENT
    ev = _SD_ACTIVE_STOP_EVENT
    if ev is not None:
        ev.set()


def _prepare_output_pcm(samples: np.ndarray, src_sr: int, dst_sr: int, dst_channels: int) -> np.ndarray:
    """Convert mono/stereo PCM cleanly to native device sample rate/channels with A2DP warm-up/tail padding."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.shape[0] == 0:
        return np.zeros((1, max(1, dst_channels)), dtype=np.float32)

    # Match channel count (duplicate mono cleanly to stereo)
    src_ch = arr.shape[1]
    if dst_channels >= 2 and src_ch == 1:
        arr = np.repeat(arr, 2, axis=1)
    elif arr.shape[1] > dst_channels:
        arr = arr[:, :dst_channels]
    elif arr.shape[1] < dst_channels:
        arr = np.pad(arr, ((0, 0), (0, dst_channels - arr.shape[1])))

    # Resample smoothly to hardware native rate so MME/Bluetooth drivers don't chop or detune
    if src_sr > 0 and dst_sr > 0 and src_sr != dst_sr:
        src_len = arr.shape[0]
        dst_len = max(1, int(round(src_len * (dst_sr / float(src_sr)))))
        x_old = np.linspace(0.0, 1.0, src_len, endpoint=False)
        x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
        out_cols = [np.interp(x_new, x_old, arr[:, c]).astype(np.float32) for c in range(arr.shape[1])]
        arr = np.column_stack(out_cols)
        sr_used = dst_sr
    else:
        sr_used = max(1, src_sr)

    # Short silence warm-up (50ms) + drain tail (160ms) so Bluetooth A2DP doesn't swallow start/end syllables
    lead_pad = np.zeros((int(sr_used * 0.05), arr.shape[1]), dtype=np.float32)
    tail_pad = np.zeros((int(sr_used * 0.16), arr.shape[1]), dtype=np.float32)
    return np.clip(np.vstack([lead_pad, arr, tail_pad]), -1.0, 1.0)


def _play_pcm_blocking(samples: np.ndarray, samplerate: int, on_start_playing=None, check_interrupted=None) -> None:
    """Play PCM via dedicated sd.OutputStream under _SD_PLAYBACK_LOCK without abrupt waveOutReset clipping."""
    global _SD_ACTIVE_STOP_EVENT
    if sd is None:
        raise RuntimeError("sounddevice audio backend is not available on this OS.")
    with _SD_PLAYBACK_LOCK:
        stop_ev = threading.Event()
        _SD_ACTIVE_STOP_EVENT = stop_ev
        try:
            dev_idx = None
            target_sr = int(samplerate)
            out_ch = 2 if (np.asarray(samples).ndim > 1 and np.asarray(samples).shape[1] >= 2) else 1
            try:
                default_out = sd.default.device[1]
                if default_out is not None and int(default_out) >= 0:
                    dev_info = sd.query_devices(int(default_out), kind="output")
                    dev_idx = int(default_out)
                    target_sr = int(dev_info.get("default_samplerate") or samplerate)
                    out_ch = min(2, max(1, int(dev_info.get("max_output_channels") or out_ch)))
            except Exception:
                pass

            pcm = _prepare_output_pcm(samples, int(samplerate), target_sr, out_ch)
            total_frames = pcm.shape[0]
            pos = [0]
            finished_ev = threading.Event()

            def _cb(outdata, frames, time_info, status):
                if stop_ev.is_set():
                    outdata.fill(0)
                    raise sd.CallbackAbort()
                start = pos[0]
                end = min(total_frames, start + frames)
                n = end - start
                if n > 0:
                    outdata[:n] = pcm[start:end]
                if n < frames:
                    outdata[n:] = 0
                    pos[0] = end
                    raise sd.CallbackStop()
                pos[0] = end

            if on_start_playing:
                on_start_playing()

            with sd.OutputStream(
                device=dev_idx,
                samplerate=target_sr,
                channels=pcm.shape[1],
                dtype="float32",
                callback=_cb,
                finished_callback=finished_ev.set,
            ) as stream:
                stream.start()
                while not finished_ev.wait(0.04):
                    if stop_ev.is_set() or check_interruption() or (check_interrupted and check_interrupted()):
                        stop_ev.set()
                        break
        finally:
            if _SD_ACTIVE_STOP_EVENT is stop_ev:
                _SD_ACTIVE_STOP_EVENT = None

def ensure_microphone_unmuted() -> bool:
    """Ensure the system default and active recording endpoints are not muted across all 6 OS profiles."""
    prof = get_os_profile()
    if prof == "ios":
        return True
    if prof == "android":
        if is_termux():
            try:
                subprocess.run(["termux-volume", "mic", "100"], capture_output=True, timeout=2)
            except Exception:
                pass
        return True
    if prof == "macos":
        try:
            subprocess.run(["osascript", "-e", "set volume input volume 90"], capture_output=True, timeout=2)
        except Exception:
            pass
        return True
    if prof in ("linux", "chromeos"):
        try:
            if prof == "chromeos":
                subprocess.run(["cras_test_client", "--capture_mute", "0"], capture_output=True, timeout=2)
            res = subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "false"], capture_output=True, timeout=2)
            if res.returncode != 0:
                subprocess.run(["amixer", "set", "Capture", "cap"], capture_output=True, timeout=2)
                subprocess.run(["amixer", "set", "Capture", "90%"], capture_output=True, timeout=2)
        except Exception:
            pass
        return True
    if prof != "windows":
        return True

    try:
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.oledll.ole32
        ole32.CoInitialize(None)

        CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
        IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
        IID_IAudioEndpointVolume = "{5CDF2C82-841E-4546-9722-0CF74078229A}"

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_byte * 8),
            ]

        def get_guid(s: str) -> GUID:
            g = GUID()
            ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
            return g

        clsid = get_guid(CLSID_MMDeviceEnumerator)
        iid_enum = get_guid(IID_IMMDeviceEnumerator)
        iid_vol = get_guid(IID_IAudioEndpointVolume)

        pEnum = ctypes.c_void_p()
        if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid_enum), ctypes.byref(pEnum)) != 0:
            return False

        vtbl = ctypes.cast(ctypes.cast(pEnum, ctypes.POINTER(ctypes.c_void_p)).contents.value, ctypes.POINTER(ctypes.c_void_p))
        EnumAudioEndpointsFunc = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)
        )(vtbl[3])

        pColl = ctypes.c_void_p()
        if EnumAudioEndpointsFunc(pEnum, 1, 1, ctypes.byref(pColl)) == 0 and pColl.value:
            coll_vtbl = ctypes.cast(ctypes.cast(pColl, ctypes.POINTER(ctypes.c_void_p)).contents.value, ctypes.POINTER(ctypes.c_void_p))
            GetCountFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.UINT))(coll_vtbl[3])
            ItemFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(coll_vtbl[4])

            count = wintypes.UINT()
            GetCountFunc(pColl, ctypes.byref(count))

            empty_guid = GUID()
            for i in range(count.value):
                pDev = ctypes.c_void_p()
                if ItemFunc(pColl, i, ctypes.byref(pDev)) == 0 and pDev.value:
                    dev_vtbl = ctypes.cast(ctypes.cast(pDev, ctypes.POINTER(ctypes.c_void_p)).contents.value, ctypes.POINTER(ctypes.c_void_p))
                    ActivateFunc = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                    )(dev_vtbl[3])

                    pEndpointVol = ctypes.c_void_p()
                    if ActivateFunc(pDev, ctypes.byref(iid_vol), 1, None, ctypes.byref(pEndpointVol)) == 0 and pEndpointVol.value:
                        vol_vtbl = ctypes.cast(ctypes.cast(pEndpointVol, ctypes.POINTER(ctypes.c_void_p)).contents.value, ctypes.POINTER(ctypes.c_void_p))
                        GetMuteFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vol_vtbl[15])
                        SetMuteFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.POINTER(GUID))(vol_vtbl[14])
                        GetVolFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(vol_vtbl[9])
                        SetVolFunc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.POINTER(GUID))(vol_vtbl[7])

                        bMute = wintypes.BOOL()
                        fVol = ctypes.c_float()
                        GetMuteFunc(pEndpointVol, ctypes.byref(bMute))
                        GetVolFunc(pEndpointVol, ctypes.byref(fVol))

                        if bMute.value:
                            SetMuteFunc(pEndpointVol, False, ctypes.byref(empty_guid))
                            print(f"[Audio] Detected and unmuted system microphone endpoint #{i}.")
                        if fVol.value < 0.70:
                            SetVolFunc(pEndpointVol, 0.90, ctypes.byref(empty_guid))
                            print(f"[Audio] Boosted microphone endpoint #{i} volume to 90%.")

                        ReleaseFunc = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vol_vtbl[2])
                        ReleaseFunc(pEndpointVol)

                    dev_ReleaseFunc = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(dev_vtbl[2])
                    dev_ReleaseFunc(pDev)

            coll_ReleaseFunc = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(coll_vtbl[2])
            coll_ReleaseFunc(pColl)

        enum_ReleaseFunc = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
        enum_ReleaseFunc(pEnum)
        return True
    except Exception as e:
        print(f"[Audio] Warning: Could not verify system microphone mute state: {e}", file=sys.stderr)
        return False

_last_beep_time = 0.0

def get_last_beep_time() -> float:
    global _last_beep_time
    return _last_beep_time

def play_beep() -> None:
    """Play a short, pleasant beep sound to notify the user to start speaking."""
    global _last_beep_time
    if not ENABLE_BEEP:
        return
        
    try:
        duration = 0.12
        frequency = 750.0
        sample_rate = 16000
        t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)
        envelope = np.sin(t * (np.pi / duration))
        wave_data = (0.25 * np.sin(2 * np.pi * frequency * t) * envelope).astype(np.float32)
        stereo_data = np.column_stack((wave_data, wave_data))
        _play_pcm_blocking(stereo_data, sample_rate)
    except Exception:
        pass
    finally:
        _last_beep_time = time.time()

def check_interruption() -> bool:
    """Check if the user pressed a key to interrupt speech playback."""
    try:
        if sys.platform == "win32":
            import msvcrt
            if msvcrt.kbhit():
                msvcrt.getch()  # Consume the keypress
                return True
        else:
            import select
            r, _, _ = select.select([sys.stdin], [], [], 0.0)
            if r:
                sys.stdin.readline()  # Consume the line
                return True
    except Exception:
        pass
    return False

def play_wav_sounddevice(path: os.PathLike, on_start_playing=None, check_interrupted=None) -> None:
    """Platform-independent WAV audio playback utilizing sounddevice."""
    try:
        with wave.open(str(path), "rb") as wf:
            samplerate = wf.getframerate()
            n_channels = wf.getnchannels()
            width = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())

            if width == 2:
                data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            elif width == 1:
                data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif width == 4:
                data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                raise ValueError(f"Unsupported sample width: {width}")

            if n_channels > 1:
                data = data.reshape(-1, n_channels)

            _play_pcm_blocking(
                data,
                samplerate,
                on_start_playing=on_start_playing,
                check_interrupted=check_interrupted,
            )
    except Exception as e:
        print(f"[Audio] sounddevice playback failed: {e}", file=sys.stderr)
        raise RuntimeError(f"sounddevice playback failed: {e}") from e

def speak_platform_native(text: str, language: str, on_start_playing=None, check_interrupted=None, on_proc_created=None) -> None:
    """Platform-native fallback text-to-speech speaker with barge-in support across all 6 OS profiles."""
    prof = get_os_profile()
    try:
        if prof == "windows":
            escaped = text.replace("'", "''").replace('"', '`"')
            code = f"$s = New-Object -ComObject SAPI.SpVoice; $s.Speak('{escaped}')"
            if on_start_playing:
                on_start_playing()
            proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif prof == "macos":
            if on_start_playing:
                on_start_playing()
            proc = subprocess.Popen(["say", text])
        elif prof == "ios":
            if on_start_playing:
                on_start_playing()
            try:
                import speech as ios_speech  # type: ignore
                ios_speech.say(text)
            except Exception:
                pass
            return
        elif prof == "android":
            if on_start_playing:
                on_start_playing()
            import shutil
            if not shutil.which("termux-tts-speak"):
                return
            proc = subprocess.Popen(["termux-tts-speak", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            # Linux / ChromeOS desktop
            import shutil
            tts_bin = next((b for b in ("spd-say", "espeak-ng", "espeak") if shutil.which(b)), None)
            if on_start_playing:
                on_start_playing()
            if not tts_bin:
                return
            proc = subprocess.Popen([tts_bin, text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        if on_proc_created:
            on_proc_created(proc)
        while proc.poll() is None:
            if check_interruption() or (check_interrupted and check_interrupted()):
                proc.terminate()
                break
            time.sleep(0.05)
    except Exception:
        pass

class SileroSegmentCollector:
    """Uses Silero VAD to detect start and end of speech segments."""
    def __init__(self, threshold: float = 0.38, min_speech_ms: int = 250, silence_ms: int = 650, max_speech_ms: int = 15000) -> None:
        if torch is not None:
            self.model, _ = torch.hub.load(
                repo_or_dir="snakers4/silero-vad",
                model="silero_vad",
                trust_repo=True,
            )
        else:
            self.model = None
        self.threshold = threshold
        self.min_samples = int(SAMPLE_RATE * min_speech_ms / 1000)
        self.silence_limit = int(SAMPLE_RATE * silence_ms / 1000)
        self.max_samples = int(SAMPLE_RATE * max_speech_ms / 1000)
        self._speech_buffer: list[np.ndarray] = []
        self._pre_roll: queue.Queue = queue.Queue(
            maxsize=max(1, int(PRE_ROLL_MS * SAMPLE_RATE / 1000 / VAD_CHUNK_SAMPLES))
        )
        self._in_speech = False
        self._silence_samples = 0

    def feed(self, chunk: np.ndarray) -> Optional[np.ndarray]:
        if chunk.ndim > 1:
            chunk = chunk.mean(axis=1).astype(np.float32)
        else:
            chunk = chunk.astype(np.float32)

        segment = None
        for start in range(0, len(chunk), VAD_CHUNK_SAMPLES):
            frame = chunk[start : start + VAD_CHUNK_SAMPLES]
            if len(frame) < VAD_CHUNK_SAMPLES:
                if len(frame) < VAD_CHUNK_SAMPLES // 2:
                    continue
                frame = np.pad(frame, (0, VAD_CHUNK_SAMPLES - len(frame)))
            finished = self._feed_frame(frame)
            if finished is not None:
                segment = finished
        return segment

    def _feed_frame(self, frame: np.ndarray) -> Optional[np.ndarray]:
        if torch is None or self.model is None:
            return None
        if self._pre_roll.full():
            try:
                self._pre_roll.get_nowait()
            except queue.Empty:
                pass
        self._pre_roll.put(frame.copy())

        with torch.inference_mode():
            tensor = torch.from_numpy(frame)
            prob = float(self.model(tensor, SAMPLE_RATE).item())
        is_speech = prob >= self.threshold

        if is_speech:
            if not self._in_speech:
                self._in_speech = True
                self._speech_buffer = []
                while not self._pre_roll.empty():
                    self._speech_buffer.append(self._pre_roll.get())
            else:
                self._speech_buffer.append(frame)
            self._silence_samples = 0
            return None

        if self._in_speech:
            self._speech_buffer.append(frame)
            self._silence_samples += len(frame)
            total_samples = sum(len(f) for f in self._speech_buffer)
            if self._silence_samples >= self.silence_limit or total_samples >= self.max_samples:
                audio = np.concatenate(self._speech_buffer)
                self._speech_buffer = []
                self._in_speech = False
                self._silence_samples = 0
                if len(audio) < self.min_samples:
                    return None
                return audio

        return None
