import sys
import threading
from typing import Optional
try:
    import torch
except Exception:
    torch = None  # type: ignore[assignment]

from config import NLLB_LANGS

class ArgosTranslator:
    """Argos Translate module supporting quick offline translations."""
    def __init__(self) -> None:
        try:
            from argostranslate import translate as argos_translate
            self._argos = argos_translate
            self._langs = {}
            self.refresh()
        except ImportError:
            self._argos = None
            self._langs = {}

    def refresh(self) -> None:
        if self._argos:
            self._langs = {lang.code: lang for lang in self._argos.get_installed_languages()}

    def _direct(self, text: str, src: str, tgt: str) -> Optional[str]:
        if not self._argos:
            return None
        source = self._langs.get(src)
        target = self._langs.get(tgt)
        if not source or not target:
            return None
        try:
            translation = source.get_translation(target)
            if translation is None:
                return None
            return translation.translate(text)
        except Exception:
            return None

    def translate(self, text: str, src: str, tgt: str) -> Optional[str]:
        if src == tgt:
            return text

        direct = self._direct(text, src, tgt)
        if direct:
            return direct

        pivot_langs = ["en", "hi"]
        for pivot in pivot_langs:
            if pivot in (src, tgt):
                continue
            first = self._direct(text, src, pivot)
            if not first:
                continue
            second = self._direct(first, pivot, tgt)
            if second:
                return second

        first = self._direct(text, src, "en")
        if first:
            second = self._direct(first, "en", tgt)
            if second:
                return second

        return None

class NLLBTranslator:
    """Fallback translator supporting FLORES-200 offline translation."""
    def __init__(self, device: str = "cpu", model_name: str = "facebook/nllb-200-distilled-600M") -> None:
        self.model_name = model_name
        self.device = "cpu" if device == "directml" else device
        self._tokenizer = None
        self._model = None
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        
        # Try loading locally first to eliminate HF Hub check delays
        try:
            self._tokenizer = AutoTokenizer.from_pretrained(self.model_name, local_files_only=True)
            if self.device != "cpu":
                dtype = torch.float16 if self.device == "cuda" else torch.float32
                self._model = AutoModelForSeq2SeqLM.from_pretrained(
                    self.model_name,
                    torch_dtype=dtype,
                    local_files_only=True
                ).to(self.device)
            else:
                self._model = AutoModelForSeq2SeqLM.from_pretrained(self.model_name, local_files_only=True)
        except Exception:
            # Fallback to online loading/checking if cache is empty or incomplete
            self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            if self.device != "cpu":
                dtype = torch.float16 if self.device == "cuda" else torch.float32
                self._model = AutoModelForSeq2SeqLM.from_pretrained(
                    self.model_name,
                    torch_dtype=dtype
                ).to(self.device)
            else:
                self._model = AutoModelForSeq2SeqLM.from_pretrained(self.model_name)
        
        self._model.eval()

    def translate(self, text: str, src: str, tgt: str) -> str:
        src_nllb = NLLB_LANGS.get(src)
        tgt_nllb = NLLB_LANGS.get(tgt)
        if not src_nllb or not tgt_nllb or src == tgt:
            return text

        with self._lock:
            self._ensure_loaded()
            assert self._tokenizer is not None
            assert self._model is not None

            self._tokenizer.src_lang = src_nllb
            encoded = self._tokenizer(text, return_tensors="pt").to(self.device)
            forced_bos = self._tokenizer.convert_tokens_to_ids(tgt_nllb)
            generated = self._model.generate(
                **encoded,
                forced_bos_token_id=forced_bos,
                max_new_tokens=128,
                max_length=None,
                num_beams=4,
                use_cache=True,
            )
            return self._tokenizer.decode(generated[0], skip_special_tokens=True)

class OfflineTranslator:
    """Wrapper that leverages Argos Translate first with NLLB-200 fallback."""
    def __init__(self, device: str = "cpu", use_nllb: bool = True) -> None:
        self.argos = ArgosTranslator()
        self.nllb = NLLBTranslator(device=device) if use_nllb else None

    def translate(self, text: str, src: str, tgt: str) -> str:
        if not text.strip() or src == tgt:
            return text

        argos_result = self.argos.translate(text, src, tgt)
        if argos_result:
            return argos_result

        if self.nllb:
            try:
                return self.nllb.translate(text, src, tgt)
            except Exception as exc:
                print(f"NLLB translation fallback failed: {exc}", file=sys.stderr)
                return text
        return text
