import os
import sys
import threading
import re
try:
    import torch
except Exception:
    torch = None  # type: ignore[assignment]
import numpy as np
try:
    import sounddevice as sd
except Exception:
    sd = None  # type: ignore[assignment]
try:
    import onnxruntime as ort
except Exception:
    ort = None  # type: ignore[assignment]
try:
    from transformers import AutoProcessor, pipeline
    from optimum.onnxruntime import ORTModelForSpeechSeq2Seq
except Exception:
    AutoProcessor = None  # type: ignore[assignment]
    pipeline = None  # type: ignore[assignment]
    ORTModelForSpeechSeq2Seq = None  # type: ignore[assignment]

from config import ROOT, NLLB_LANGS, LANGUAGE_NAMES

def detect_hardware() -> tuple[str, str, str]:
    """Detect available hardware acceleration for torch models and Whisper."""
    torch_device = "cpu"
    if torch is not None:
        try:
            if torch.cuda.is_available():
                torch_device = "cuda"
            elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                torch_device = "mps"
            else:
                try:
                    import torch_directml
                    if torch_directml.is_available():
                        torch_device = "directml"
                except ImportError:
                    pass
        except Exception:
            torch_device = "cpu"

    whisper_device = "cpu"
    whisper_compute_type = "int8"
    available = ort.get_available_providers() if ort is not None else []
    if "CUDAExecutionProvider" in available:
        whisper_device = "cuda"
        whisper_compute_type = "float16"
    elif "DmlExecutionProvider" in available:
        whisper_device = "dml"
        whisper_compute_type = "int8"
    elif "CoreMLExecutionProvider" in available:
        whisper_device = "coreml"
        whisper_compute_type = "float16"

    return torch_device, whisper_device, whisper_compute_type

def get_default_input_device() -> int:
    """
    Dynamically fetch the best active physical input device index.
    Prioritizes the Windows default input device and physical hardware mics.
    Strictly deprioritizes virtual audio drivers (DroidCam, Stereo Mix, Cable, Mapper).
    """
    if sd is None:
        return -1
    import re
    try:
        devices = sd.query_devices()
        # 1. First check if Windows System Default input device is a real physical mic
        try:
            default_in = sd.default.device[0]
            if default_in is not None and 0 <= default_in < len(devices):
                d = devices[default_in]
                d_name = d.get("name", "").lower()
                is_virtual = any(v in d_name for v in ["droidcam", "stereo mix", "virtual", "loopback", "mapper", "steam"])
                if d.get("max_input_channels", 0) > 0 and not is_virtual:
                    return default_in
        except Exception:
            default_in = None

        # Avoid hijacking A2DP Bluetooth stereo headphones into Hands-Free SCO mode when a real physical mic exists
        out_is_bt_stereo = False
        try:
            default_out = sd.default.device[1]
            if default_out is not None and 0 <= default_out < len(devices):
                out_name = devices[default_out].get("name", "").lower()
                if "stereo" in out_name or "a2dp" in out_name or ("headphones" in out_name and "realtek" not in out_name):
                    out_is_bt_stereo = True
        except Exception:
            pass

        candidates = []
        for idx, d in enumerate(devices):
            if d.get("max_input_channels", 0) > 0:
                name_lower = d.get("name", "").lower()
                hostapi = d.get("hostapi", 0)
                
                # Check host API compatibility for Windows
                if hostapi not in (0, 1, 2) and sys.platform == "win32":
                    continue
                
                # Filter out virtual/loopback devices to lowest priority
                is_virtual = any(v in name_lower for v in ["droidcam", "stereo mix", "virtual", "loopback", "cable", "mapper", "steam"])
                is_bt_hfp = any(b in name_lower for b in ["hands-free", "hfp", "ag audio"])
                
                if is_virtual:
                    priority = 10  # Deprioritize virtual drivers
                elif out_is_bt_stereo and is_bt_hfp:
                    priority = 5   # Keep A2DP stereo output unmuted unless no other physical mic exists
                elif bool(re.search(r"\b(headset|jackpod|jackpods|airpod|airpods|bluetooth|wireless|usb|hands-free|earphone|external|yeti|rode|hyperx)\b", name_lower)):
                    priority = 0  # Connected Headsets, Bluetooth mics, USB mics
                elif "array" in name_lower:
                    priority = 1  # Built-in Microphone arrays (Realtek Audio)
                else:
                    priority = 2  # Other physical input devices

                candidates.append((priority, idx, d))

        if candidates:
            candidates.sort(key=lambda x: (x[0], x[1]))
            return candidates[0][1]

        if default_in is not None and default_in >= 0:
            return default_in
    except Exception:
        pass
    return 0

def normalize_audio(audio: np.ndarray) -> np.ndarray:
    """Normalize audio level to prevent Whisper clipping."""
    audio = audio.astype(np.float32)
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-6:
        return audio
    return (audio / peak * 0.92).astype(np.float32)

def preprocess_audio(audio: np.ndarray) -> np.ndarray:
    """Apply signal normalization."""
    audio = audio.astype(np.float32)
    return normalize_audio(audio)

from typing import Optional

_WHISPER_INSTANCES: dict = {}

class WhisperEngine:
    """ASR Engine leveraging ONNX Runtime via Hugging Face Optimum with lazy model loading and instance caching."""
    def __new__(cls, model_size: str = "small", device: str = "auto", compute_type: str = "int8", cpu_threads: Optional[int] = None):
        key = (model_size, device, compute_type)
        if key in _WHISPER_INSTANCES:
            return _WHISPER_INSTANCES[key]
        instance = super().__new__(cls)
        _WHISPER_INSTANCES[key] = instance
        return instance

    def __init__(self, model_size: str = "small", device: str = "auto", compute_type: str = "int8", cpu_threads: Optional[int] = None) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        self.lock = threading.RLock()  # Use re-entrant lock to prevent deadlocks
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        # Utilize all available CPU cores by default across all platforms
        self.cpu_threads = cpu_threads if cpu_threads is not None else (os.cpu_count() or 4)
        self.model = None
        self.processor = None
        self.pipe = None
        self.provider = "CPUExecutionProvider"
        self._is_loaded = False
        self._prompt_ids_cache: dict = {}

    def _ensure_loaded(self) -> None:
        """Load Whisper ONNX model, processor, and pipeline on-demand when first required."""
        if self._is_loaded and self.pipe is not None:
            return
        if ORTModelForSpeechSeq2Seq is None or ort is None:
            raise RuntimeError("Whisper ONNX runtime / optimum dependencies are not installed on this device.")
        with self.lock:
            if self._is_loaded and self.pipe is not None:
                return

            local_path = ROOT / "models" / f"whisper-{self.model_size}-onnx-quantized"

            # Configure session options with multi-core parallelism and all graph optimizations
            session_options = ort.SessionOptions()
            session_options.enable_mem_pattern = False
            session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            session_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session_options.log_severity_level = 3
            session_options.intra_op_num_threads = self.cpu_threads
            session_options.inter_op_num_threads = self.cpu_threads

            # Determine execution provider:
            # 1. NVIDIA CUDA is used when available (all CUDA cores).
            # 2. DML (DirectML GPU across NVIDIA, AMD Radeon, Intel Arc) when requested or on capable GPUs.
            # 3. CoreML on Apple Silicon.
            # 4. Fallback to CPUExecutionProvider using all CPU cores.
            self.provider = "CPUExecutionProvider"
            available = ort.get_available_providers()

            if self.device != "cpu":
                if "CUDAExecutionProvider" in available:
                    self.provider = "CUDAExecutionProvider"
                elif "CoreMLExecutionProvider" in available:
                    self.provider = "CoreMLExecutionProvider"
                elif "DmlExecutionProvider" in available:
                    if self.device in ["gpu", "dml"]:
                        self.provider = "DmlExecutionProvider"
                    else:
                        try:
                            if sys.platform == "win32":
                                import subprocess
                                gpu_check = subprocess.run(
                                    ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                                    capture_output=True,
                                    text=True,
                                    timeout=3
                                )
                                gpu_name = gpu_check.stdout.lower()
                                if any(k in gpu_name for k in ["nvidia", "geforce", "rtx", "gtx", "radeon", "amd", "arc", "iris xe"]):
                                    self.provider = "DmlExecutionProvider"
                                else:
                                    self.provider = "CPUExecutionProvider"
                            else:
                                self.provider = "CPUExecutionProvider"
                        except Exception:
                            self.provider = "CPUExecutionProvider"
                else:
                    self.provider = "CPUExecutionProvider"

            print(f"ONNX Runtime selected provider: {self.provider} (using {self.cpu_threads} CPU cores/threads)")

            model_id = f"openai/whisper-{self.model_size}"
            local_model_exists = local_path.exists() and any(local_path.iterdir())

            # If the local model exists, tell the entire HuggingFace Hub stack to
            # skip all network checks. This avoids 5-retry hangs (~40 s) when
            # the machine has no internet connection.
            if local_model_exists:
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                os.environ.setdefault("HF_DATASETS_OFFLINE", "1")
                os.environ.setdefault("HF_HUB_OFFLINE", "1")

            try:
                if local_model_exists:
                    print(f"Loading local Quantized Whisper ONNX model from: {local_path} on {self.provider}")
                    self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                        str(local_path),
                        provider=self.provider,
                        encoder_file_name="encoder_model_quantized.onnx",
                        decoder_file_name="decoder_model_merged_quantized.onnx",
                        decoder_with_past_file_name="decoder_model_merged_quantized.onnx",
                        session_options=session_options,
                        use_cache=True,
                        local_files_only=True
                    )
                else:
                    # Fallback download/convert quantized files
                    onnx_model_id = f"onnx-community/whisper-{self.model_size}"
                    print(f"Quantized Whisper ONNX model not found locally under {local_path}.")
                    print(f"Downloading pre-exported quantized ONNX model '{onnx_model_id}' (this can take a few minutes)...")
                    try:
                        self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                            onnx_model_id,
                            subfolder="onnx",
                            encoder_file_name="encoder_model_quantized.onnx",
                            decoder_file_name="decoder_model_merged_quantized.onnx",
                            decoder_with_past_file_name="decoder_model_merged_quantized.onnx",
                            provider=self.provider,
                            session_options=session_options,
                            use_cache=True
                        )
                    except Exception as e:
                        print(f"Failed to load quantized ONNX model: {e}. Exporting FP32 model on-the-fly...")
                        self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                            model_id,
                            export=True,
                            provider=self.provider,
                            session_options=session_options,
                            use_cache=True
                        )
            except Exception as load_err:
                if self.provider != "CPUExecutionProvider":
                    print(f"[Warning] Failed to initialize model on {self.provider} ({load_err}). Falling back to CPUExecutionProvider...")
                    self.provider = "CPUExecutionProvider"
                    self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                        str(local_path) if local_model_exists else model_id,
                        export=not local_model_exists,
                        provider=self.provider,
                        encoder_file_name="encoder_model_quantized.onnx" if local_model_exists else None,
                        decoder_file_name="decoder_model_merged_quantized.onnx" if local_model_exists else None,
                        decoder_with_past_file_name="decoder_model_merged_quantized.onnx" if local_model_exists else None,
                        session_options=session_options,
                        use_cache=True,
                        local_files_only=local_model_exists
                    )
                else:
                    raise load_err

            # Load processor from local path when available (avoids HF Hub network check)
            if local_model_exists:
                self.processor = AutoProcessor.from_pretrained(
                    str(local_path), local_files_only=True
                )
            else:
                self.processor = AutoProcessor.from_pretrained(model_id)

            # Ensure generation config is up to date with task_to_id and lang_to_id (prevents ValueError)
            try:
                from transformers import GenerationConfig
                try:
                    if local_model_exists:
                        # Load from local path first — avoids any HF Hub network call
                        self.model.generation_config = GenerationConfig.from_pretrained(
                            str(local_path), local_files_only=True
                        )
                    else:
                        # Online fetch (only reached when model was just downloaded)
                        self.model.generation_config = GenerationConfig.from_pretrained(model_id)
                        try:
                            self.model.generation_config.save_pretrained(str(local_path))
                        except Exception:
                            pass
                except Exception:
                    # Last-resort: try remote (may fail offline — caught below)
                    try:
                        self.model.generation_config = GenerationConfig.from_pretrained(model_id)
                    except Exception:
                        pass  # Keep whatever generation_config the model already has

                if not hasattr(self.model.generation_config, "is_multilingual") or self.model.generation_config.is_multilingual is None:
                    self.model.generation_config.is_multilingual = True
                if not hasattr(self.model.generation_config, "task_to_id") or not self.model.generation_config.task_to_id:
                    self.model.generation_config.task_to_id = {
                        "transcribe": self.processor.tokenizer.convert_tokens_to_ids("<|transcribe|>"),
                        "translate": self.processor.tokenizer.convert_tokens_to_ids("<|translate|>")
                    }
                if not hasattr(self.model.generation_config, "lang_to_id") or not self.model.generation_config.lang_to_id:
                    lang_to_id = {}
                    if hasattr(self.processor.tokenizer, "lang_code_to_id"):
                        for lang_code, token_id in self.processor.tokenizer.lang_code_to_id.items():
                            clean_code = lang_code.strip("<|>")
                            lang_to_id[clean_code] = token_id
                    self.model.generation_config.lang_to_id = lang_to_id
            except Exception as e:
                print(f"Warning: Could not update generation config: {e}")

            # Patch _prepare_decoder_input_ids to convert prompt_ids (numpy.ndarray) to PyTorch tensor
            original_prepare = self.model._prepare_decoder_input_ids

            def patched_prepare(*args, **kwargs):
                if "prompt_ids" in kwargs and kwargs["prompt_ids"] is not None:
                    pids = kwargs["prompt_ids"]
                    if isinstance(pids, np.ndarray):
                        kwargs["prompt_ids"] = torch.from_numpy(pids).to(kwargs.get("device", torch.device("cpu")))
                    elif isinstance(pids, list):
                        kwargs["prompt_ids"] = torch.tensor(pids, dtype=torch.long, device=kwargs.get("device", torch.device("cpu")))
                return original_prepare(*args, **kwargs)

            self.model._prepare_decoder_input_ids = patched_prepare

            self.pipe = pipeline(
                "automatic-speech-recognition",
                model=self.model,
                tokenizer=self.processor.tokenizer,
                feature_extractor=self.processor.feature_extractor,
                chunk_length_s=30,
                batch_size=1
            )
            self._is_loaded = True

    def unload_model(self) -> None:
        """Unload Whisper model and pipeline to release RAM/VRAM when idle."""
        with self.lock:
            self.pipe = None
            self.model = None
            self.processor = None
            self._is_loaded = False
            import gc
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    def fallback_to_cpu(self) -> None:
        """Fallback to CPU Execution Provider if GPU fails or is suspended."""
        self.provider = "CPUExecutionProvider"
        print("\nRe-loading Quantized Whisper ONNX model on CPU (stability fallback)...")
        
        # Clean up the old pipeline and model to release GPU resources and avoid GC errors during device suspension
        try:
            self.pipe = None
            self.model = None
            import gc
            gc.collect()
        except Exception as cleanup_err:
            print(f"[Warning] Ignored exception during GPU model cleanup: {cleanup_err}")
            
        session_options = ort.SessionOptions()
        session_options.enable_mem_pattern = False
        session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        session_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session_options.log_severity_level = 3
        session_options.intra_op_num_threads = self.cpu_threads
        session_options.inter_op_num_threads = self.cpu_threads
        
        local_path = ROOT / "models" / f"whisper-{self.model_size}-onnx-quantized"
        model_id = f"openai/whisper-{self.model_size}"
        local_model_exists = local_path.exists() and any(local_path.iterdir())
        
        if local_model_exists:
            self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                str(local_path),
                provider=self.provider,
                encoder_file_name="encoder_model_quantized.onnx",
                decoder_file_name="decoder_model_merged_quantized.onnx",
                decoder_with_past_file_name="decoder_model_merged_quantized.onnx",
                session_options=session_options,
                use_cache=True,
                local_files_only=True
            )
        else:
            self.model = ORTModelForSpeechSeq2Seq.from_pretrained(
                model_id,
                export=True,
                provider=self.provider,
                session_options=session_options,
                use_cache=True
            )
            
        original_prepare = self.model._prepare_decoder_input_ids
        def patched_prepare(*args, **kwargs):
            if "prompt_ids" in kwargs and kwargs["prompt_ids"] is not None:
                pids = kwargs["prompt_ids"]
                if isinstance(pids, np.ndarray):
                    kwargs["prompt_ids"] = torch.from_numpy(pids).to(kwargs.get("device", torch.device("cpu")))
                elif isinstance(pids, list):
                    kwargs["prompt_ids"] = torch.tensor(pids, dtype=torch.long, device=kwargs.get("device", torch.device("cpu")))
            return original_prepare(*args, **kwargs)
        self.model._prepare_decoder_input_ids = patched_prepare
        
        # Ensure generation config is up to date
        try:
            from transformers import GenerationConfig
            try:
                if local_model_exists:
                    self.model.generation_config = GenerationConfig.from_pretrained(
                        str(local_path), local_files_only=True
                    )
                else:
                    self.model.generation_config = GenerationConfig.from_pretrained(model_id)
            except Exception:
                try:
                    self.model.generation_config = GenerationConfig.from_pretrained(model_id)
                except Exception:
                    pass
            
            if not hasattr(self.model.generation_config, "is_multilingual") or self.model.generation_config.is_multilingual is None:
                self.model.generation_config.is_multilingual = True
            if not hasattr(self.model.generation_config, "task_to_id") or not self.model.generation_config.task_to_id:
                self.model.generation_config.task_to_id = {
                    "transcribe": self.processor.tokenizer.convert_tokens_to_ids("<|transcribe|>"),
                    "translate": self.processor.tokenizer.convert_tokens_to_ids("<|translate|>")
                }
            if not hasattr(self.model.generation_config, "lang_to_id") or not self.model.generation_config.lang_to_id:
                lang_to_id = {}
                if hasattr(self.processor.tokenizer, "lang_code_to_id"):
                    for lang_code, token_id in self.processor.tokenizer.lang_code_to_id.items():
                        clean_code = lang_code.strip("<|>")
                        lang_to_id[clean_code] = token_id
                self.model.generation_config.lang_to_id = lang_to_id
        except Exception:
            pass
            
        self.pipe = pipeline(
            "automatic-speech-recognition",
            model=self.model,
            tokenizer=self.processor.tokenizer,
            feature_extractor=self.processor.feature_extractor,
            chunk_length_s=30,
            batch_size=1
        )
        self._is_loaded = True
        print("WhisperEngine fallback to CPU completed successfully.\n")

    def transcribe(self, audio: np.ndarray, language: Optional[str] = None, is_draft: bool = False, is_wake_word: bool = False, prompt_text: Optional[str] = None) -> tuple[str, str, float]:
        # Quick exit if audio is empty or contains only silence (prevents looping/hallucinations)
        if len(audio) == 0 or np.max(np.abs(audio)) < 1e-4:
            return "", "en", 0.0

        # Don't trigger heavy model load on intermediate streaming drafts
        if is_draft and not self._is_loaded:
            return "", "en", 0.0

        self._ensure_loaded()

        audio = normalize_audio(audio)
        
        p_text = prompt_text or "Jarvis, Bluetooth, Wi-Fi, USB, send file, transfer file, English, Hindi, Gujarati. Open YouTube, open Bluetooth, open Settings, open calculator, VS Code, open ACPC. translate this."
        if p_text in self._prompt_ids_cache:
            prompt_ids = self._prompt_ids_cache[p_text]
        else:
            prompt_ids = self.processor.tokenizer.get_prompt_ids(p_text)
            self._prompt_ids_cache[p_text] = prompt_ids
        
        if is_draft:
            max_tokens = 20
        elif is_wake_word:
            max_tokens = 12
        else:
            max_tokens = 48

        generate_kwargs = {
            "task": "transcribe",
            "prompt_ids": prompt_ids,
            "max_new_tokens": max_tokens,
            "num_beams": 1,
            "repetition_penalty": 1.15,
            "no_repeat_ngram_size": 4,
            "use_cache": True
        }
        if language:
            generate_kwargs["language"] = language
            
        try:
            if is_draft:
                # If GPU/CPU model execution is busy, discard draft to prevent freezing/lagging
                acquired = self.lock.acquire(blocking=False)
                if not acquired:
                    return "", "en", 0.0
                try:
                    res = self.pipe(
                        audio,
                        return_language=True,
                        generate_kwargs=generate_kwargs
                    )
                finally:
                    self.lock.release()
            else:
                # For final transcription, block until we acquire the lock
                with self.lock:
                    res = self.pipe(
                        audio,
                        return_language=True,
                        generate_kwargs=generate_kwargs
                    )
        except Exception as e:
            if self.provider != "CPUExecutionProvider":
                print(f"\n[Warning] ASR execution failed on GPU ({self.provider}). Falling back to CPU: {e}")
                with self.lock:
                    if self.provider != "CPUExecutionProvider":
                        self.fallback_to_cpu()
                # Retry transcription on CPU
                return self.transcribe(audio, language, is_draft, is_wake_word, prompt_text=prompt_text)
            else:
                raise e
        
        text = res.get("text", "").strip()
        
        # Filter out common Whisper hallucination phrases on silence/noise
        hallucinations = {
            "thanks for watching", "thanks for watching.", "thank you for watching", "thank you for watching.",
            "please subscribe", "please subscribe.", "subtitles by", "subtitles by ", "subscribe",
            "thank you", "thank you.", "you"
        }
        text_clean = re.sub(r"[^\w\s]", "", text.lower()).strip()
        if text_clean in hallucinations:
            text = ""
        
        whisper_lang = "en"
        if "chunks" in res and len(res["chunks"]) > 0:
            full_lang = res["chunks"][0].get("language")
            if full_lang:
                whisper_lang = LANGUAGE_NAMES.get(full_lang.lower(), "en")
            
        prob = 0.99 if whisper_lang == "en" else 0.95

        return text, whisper_lang, prob


def detect_language_hybrid(text: str, whisper_lang: str, whisper_prob: float) -> tuple[str, float]:
    """Ensemble classifier using script heuristics, langdetect, and Whisper prediction."""
    if not text.strip():
        return whisper_lang, whisper_prob

    # 1. Unicode Script Range Counting
    script_counts = {
        "hi_mr": 0,  # Devanagari (Hindi/Marathi)
        "gu": 0,     # Gujarati
        "ur": 0,     # Perso-Arabic (Urdu)
        "pa": 0,     # Gurmukhi (Punjabi)
        "bn": 0,     # Bengali
        "ta": 0,     # Tamil
        "te": 0,     # Telugu
        "kn": 0,     # Kannada
        "ml": 0,     # Malayalam
        "en": 0,     # Latin (English)
    }
    total_chars = 0
    for char in text:
        if char.isspace() or char in ".,!?()[]{}:;-\"'`/\\@#%^&*+=-_।":
            continue
        cp = ord(char)
        if 0x0900 <= cp <= 0x097F:
            script_counts["hi_mr"] += 1
        elif 0x0A80 <= cp <= 0x0AFF:
            script_counts["gu"] += 1
        elif (0x0600 <= cp <= 0x06FF) or (0x0750 <= cp <= 0x077F) or (0xFB50 <= cp <= 0xFDFF) or (0xFE70 <= cp <= 0xFEFF):
            script_counts["ur"] += 1
        elif 0x0A00 <= cp <= 0x0A7F:
            script_counts["pa"] += 1
        elif 0x0980 <= cp <= 0x09FF:
            script_counts["bn"] += 1
        elif 0x0B80 <= cp <= 0x0BFF:
            script_counts["ta"] += 1
        elif 0x0C00 <= cp <= 0x0C7F:
            script_counts["te"] += 1
        elif 0x0C80 <= cp <= 0x0CFF:
            script_counts["kn"] += 1
        elif 0x0D00 <= cp <= 0x0D7F:
            script_counts["ml"] += 1
        elif (65 <= cp <= 90) or (97 <= cp <= 122):
            script_counts["en"] += 1
        total_chars += 1

    script_ratios = {}
    if total_chars > 0:
        for k, count in script_counts.items():
            ratio = count / total_chars
            if k == "hi_mr":
                script_ratios["hi"] = ratio
                script_ratios["mr"] = ratio
            else:
                script_ratios[k] = ratio
    else:
        for k in ["en", "hi", "ur", "gu", "pa", "mr", "bn", "ta", "te", "kn", "ml"]:
            script_ratios[k] = 0.0

    # 2. Text Classification (langdetect)
    langdetect_scores = {}
    try:
        from langdetect import detect_langs
        predictions = detect_langs(text)
        for p in predictions:
            l_code = p.lang
            if l_code == "bp":  # langdetect normalization
                l_code = "bn"
            langdetect_scores[l_code] = p.prob
    except Exception:
        pass

    # 3. Ensemble Voting Calculation
    candidates = list(set(["en", "hi", "ur", "gu", "pa", "mr", "bn", "ta", "te", "kn", "ml", whisper_lang] + list(langdetect_scores.keys())))
    ensemble_scores = {}

    w_whisper = 0.3
    w_script = 0.5
    w_text = 0.2

    for cand in candidates:
        s_whisp = 1.0 if whisper_lang == cand else 0.0
        s_whisp *= whisper_prob

        s_script = script_ratios.get(cand, 0.0)
        s_text = langdetect_scores.get(cand, 0.0)

        ensemble_scores[cand] = w_whisper * s_whisp + w_script * s_script + w_text * s_text

    best_lang = max(ensemble_scores, key=ensemble_scores.get)
    best_score = ensemble_scores[best_lang]

    # Override heuristic checks for similar scripts / languages
    if script_ratios.get("hi", 0.0) > 0.3 and best_lang in ["ur", "en"]:
        hi_score = ensemble_scores.get("hi", 0.0)
        mr_score = ensemble_scores.get("mr", 0.0)
        best_lang = "hi" if hi_score >= mr_score else "mr"
        best_score = max(hi_score, mr_score)

    if script_ratios.get("ur", 0.0) > 0.3 and best_lang != "ur":
        best_lang = "ur"
        best_score = ensemble_scores["ur"]

    if script_ratios.get("gu", 0.0) > 0.3 and best_lang != "gu":
        best_lang = "gu"
        best_score = ensemble_scores["gu"]

    if script_ratios.get("pa", 0.0) > 0.3 and best_lang != "pa":
        best_lang = "pa"
        best_score = ensemble_scores["pa"]

    if script_ratios.get("ta", 0.0) > 0.3 and best_lang != "ta":
        best_lang = "ta"
        best_score = ensemble_scores["ta"]

    if script_ratios.get("te", 0.0) > 0.3 and best_lang != "te":
        best_lang = "te"
        best_score = ensemble_scores["te"]

    if script_ratios.get("en", 0.0) > 0.9 and best_lang != "en":
        if whisper_lang == "en" or whisper_prob < 0.8:
            best_lang = "en"
            best_score = ensemble_scores["en"]

    return best_lang, best_score
