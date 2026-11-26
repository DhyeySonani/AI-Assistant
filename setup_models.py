"""
One-time setup: download Piper voices, Argos translation packs, and (optionally) NLLB.

Run after:  python -m pip install -r requirements.txt
Then:       python setup_models.py
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import requests
from huggingface_hub import hf_hub_download, snapshot_download

ROOT = Path(__file__).resolve().parent
VOICES_DIR = ROOT / "voices"
PIPER_DIR = ROOT / "piper"

# Piper voice files (model + config) from rhasspy/piper-voices + community Gujarati voice
VOICE_DOWNLOADS = {
    "en": {
        "repo": "rhasspy/piper-voices",
        "files": [
            "en/en_US/lessac/medium/en_US-lessac-medium.onnx",
            "en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
        ],
        "local_names": [
            "en_US-lessac-medium.onnx",
            "en_US-lessac-medium.onnx.json",
        ],
    },
    "hi": {
        "repo": "rhasspy/piper-voices",
        "files": [
            "hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx",
            "hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx.json",
        ],
        "local_names": [
            "hi_IN-pratham-medium.onnx",
            "hi_IN-pratham-medium.onnx.json",
        ],
    },
    "gu": {
        "repo": "Arjun4707/piper-gujarati-male",
        "files": [
            "gu_epoch229.onnx",
            "gu_epoch229.onnx.json",
        ],
        "local_names": [
            "gu_IN-medium.onnx",
            "gu_IN-medium.onnx.json",
        ],
    },
}

# Argos packages for en <-> hi pivot chains (Gujarati uses NLLB fallback)
ARGOS_PACKAGES = [
    "translate-en_hi",
    "translate-hi_en",
]


def download_piper_windows() -> None:
    """Download Piper CLI for Windows if not already present."""
    piper_exe = PIPER_DIR / "piper.exe"
    if piper_exe.exists():
        print(f"Piper CLI already present: {piper_exe}")
        return

    url = (
        "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/"
        "piper_windows_amd64.zip"
    )
    print("Downloading Piper CLI for Windows...")
    PIPER_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = PIPER_DIR / "piper_windows_amd64.zip"

    with requests.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()
        with open(zip_path, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1 << 20):
                if chunk:
                    handle.write(chunk)

    import zipfile

    with zipfile.ZipFile(zip_path, "r") as archive:
        archive.extractall(PIPER_DIR)
    zip_path.unlink(missing_ok=True)
    print(f"Piper CLI installed to {PIPER_DIR}")


def download_voices(languages: list[str]) -> None:
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    for code in languages:
        spec = VOICE_DOWNLOADS[code]
        for remote, local in zip(spec["files"], spec["local_names"], strict=True):
            dest = VOICES_DIR / local
            if dest.exists():
                print(f"Voice already exists: {dest.name}")
                continue
            print(f"Downloading {code} voice: {local} ...")
            path = hf_hub_download(
                repo_id=spec["repo"],
                filename=remote,
                local_dir=VOICES_DIR,
                local_dir_use_symlinks=False,
            )
            downloaded = Path(path)
            if downloaded.resolve() != dest.resolve():
                dest.write_bytes(downloaded.read_bytes())
            print(f"  -> {dest}")
    import shutil
    for sub in ("en", "hi", "gu", ".cache"):
        p = VOICES_DIR / sub
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)


def install_argos_packages() -> None:
    print("Updating Argos package index...")
    subprocess.run([sys.executable, "-m", "argostranslate.argospm", "update"], check=False)

    for package in ARGOS_PACKAGES:
        print(f"Installing Argos package: {package}")
        subprocess.run(
            [sys.executable, "-m", "argostranslate.argospm", "install", package],
            check=False,
        )


def prefetch_nllb() -> None:
    """Warm-download NLLB tokenizer + weights (used as Gujarati translation fallback)."""
    print("Prefetching NLLB-200-distilled-600M (fallback translator)...")
    from transformers import AutoTokenizer, AutoModelForSeq2SeqLM

    AutoTokenizer.from_pretrained("facebook/nllb-200-distilled-600M")
    AutoModelForSeq2SeqLM.from_pretrained("facebook/nllb-200-distilled-600M")
    print("NLLB tokenizer and model weights cached successfully.")


def download_whisper(model_size: str) -> None:
    """Download Quantized Whisper ONNX model directly via Hugging Face Hub to models/whisper-{model_size}-onnx-quantized."""
    import shutil
    dest_dir = ROOT / "models" / f"whisper-{model_size}-onnx-quantized"
    if (dest_dir / "encoder_model_quantized.onnx").exists() and (dest_dir / "decoder_model_merged_quantized.onnx").exists():
        print(f"Whisper {model_size} Quantized ONNX model already present: {dest_dir}")
        return

    repo_id = f"onnx-community/whisper-{model_size}"
    if model_size in ["medium", "large-v3"]:
        repo_id = f"onnx-community/whisper-{model_size}-ONNX"
    print(f"\nDownloading Quantized Whisper {model_size} ONNX model from '{repo_id}' (Int8 quantized files)...")

    dest_dir.mkdir(parents=True, exist_ok=True)
    required_files = [
        "added_tokens.json",
        "config.json",
        "generation_config.json",
        "merges.txt",
        "normalizer.json",
        "preprocessor_config.json",
        "special_tokens_map.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.json",
        "onnx/encoder_model_quantized.onnx",
        "onnx/decoder_model_merged_quantized.onnx",
    ]
    for remote_name in required_files:
        local_dest = dest_dir / Path(remote_name).name
        if local_dest.exists():
            continue
        try:
            dl_path = Path(
                hf_hub_download(
                    repo_id=repo_id,
                    filename=remote_name,
                    local_dir=dest_dir,
                    local_dir_use_symlinks=False,
                )
            )
            if dl_path.resolve() != local_dest.resolve():
                shutil.copy2(dl_path, local_dest)
        except Exception as err:
            if remote_name in ("onnx/encoder_model_quantized.onnx", "onnx/decoder_model_merged_quantized.onnx", "config.json"):
                raise RuntimeError(f"Failed downloading essential Whisper file {remote_name}: {err}") from err

    # Remove nested onnx/ and .cache/ staging folders left by hf_hub_download
    for cleanup_dir in (dest_dir / "onnx", dest_dir / ".cache"):
        if cleanup_dir.exists():
            shutil.rmtree(cleanup_dir, ignore_errors=True)
    redundant_past = dest_dir / "decoder_with_past_model.onnx"
    if redundant_past.exists():
        redundant_past.unlink()
    print(f"Whisper {model_size} Quantized ONNX model saved to local directory: {dest_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Download offline speech assistant models")
    parser.add_argument(
        "--languages",
        default="en,hi,gu",
        help="Comma-separated TTS voice languages to download (default: en,hi,gu)",
    )
    parser.add_argument(
        "--whisper-model",
        default="small",
        help="Whisper model size to download (default: small)",
    )
    parser.add_argument("--skip-argos", action="store_true")
    parser.add_argument("--skip-nllb", action="store_true")
    parser.add_argument("--skip-piper-cli", action="store_true")
    parser.add_argument("--skip-whisper", action="store_true")
    args = parser.parse_args()

    langs = [x.strip().lower() for x in args.languages.split(",") if x.strip()]
    for code in langs:
        if code not in VOICE_DOWNLOADS:
            raise SystemExit(f"Unknown voice language: {code}. Supported: {list(VOICE_DOWNLOADS)}")

    if not args.skip_piper_cli and sys.platform == "win32":
        download_piper_windows()

    download_voices(langs)

    if not args.skip_argos:
        install_argos_packages()

    if not args.skip_nllb:
        prefetch_nllb()

    if not args.skip_whisper:
        download_whisper(args.whisper_model)

    print()
    print("Setup complete. Run the assistant with:")
    print(f"  python \"{ROOT / 'interactive_speech_assistant.py'}\"")


if __name__ == "__main__":
    main()
