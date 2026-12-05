"""Stage offline mobile AI models & native runtime artifacts for Android & iOS.

Downloads and normalizes verified quantized models from k2-fsa/sherpa-onnx and
Xenova/nllb-200-distilled-600M into:
  - android/app/libs/sherpa-onnx-static-link-onnxruntime.aar
  - android/app/src/main/assets/mobile_models/
  - ios/Sources/Resources/mobile_models/

Layout inside mobile_models/:
  - silero_vad.int8.onnx
  - whisper-small/{encoder.int8.onnx, decoder.int8.onnx, tokens.txt}
  - piper-en/{model.onnx, tokens.txt, lexicon.txt}
  - nllb/{encoder_model_quantized.onnx, decoder_model_merged_quantized.onnx,
          nllb_vocab.txt, nllb_merges.txt, nllb_meta.json}
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "models" / ".mobile_cache"

SHERPA_AAR_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.3/"
    "sherpa-onnx-static-link-onnxruntime-2.0.3.aar"
)
SILERO_VAD_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "silero_vad.int8.onnx"
)
WHISPER_MEDIUM_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-whisper-medium.tar.bz2"
)
PIPER_EN_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "vits-piper-en_US-lessac-medium-int8.tar.bz2"
)
LEXICON_EN_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "lexicon-en-us.txt"
)

NLLB_REPO = "Xenova/nllb-200-distilled-600M"
NLLB_FILES = {
    "encoder_model_quantized.onnx": f"https://huggingface.co/{NLLB_REPO}/resolve/main/onnx/encoder_model_quantized.onnx",
    "decoder_model_merged_quantized.onnx": f"https://huggingface.co/{NLLB_REPO}/resolve/main/onnx/decoder_model_merged_quantized.onnx",
    "tokenizer.json": f"https://huggingface.co/{NLLB_REPO}/resolve/main/tokenizer.json",
    "config.json": f"https://huggingface.co/{NLLB_REPO}/resolve/main/config.json",
}


def download_file(url: str, dest: Path, min_bytes: int = 1024) -> Path:
    """Download URL atomically to dest if not already cached and valid."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size >= min_bytes:
        print(f"[cache hit] {dest.name} ({dest.stat().st_size:,} bytes)")
        return dest

    if f"/{NLLB_REPO}/resolve/main/" in url:
        try:
            from huggingface_hub import hf_hub_download

            rel_path = url.split("/resolve/main/", 1)[1]
            cached = Path(hf_hub_download(repo_id=NLLB_REPO, filename=rel_path))
            if cached.exists() and cached.stat().st_size >= min_bytes:
                shutil.copy2(cached, dest)
                print(f"[hf cache] {dest.name} ({dest.stat().st_size:,} bytes)")
                return dest
        except Exception:
            pass

    tmp = dest.with_suffix(dest.suffix + ".tmp")
    print(f"[downloading] {url} -> {dest}")
    req = urllib.request.Request(url, headers={"User-Agent": "JarvisMobilePackager/1.0"})
    with urllib.request.urlopen(req, timeout=300) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    os.replace(tmp, dest)
    size = dest.stat().st_size
    if size < min_bytes:
        if dest.exists():
            dest.unlink()
        raise RuntimeError(f"Downloaded file {dest} too small ({size} bytes < {min_bytes})")
    print(f"[downloaded] {dest.name} ({size:,} bytes)")
    return dest


def _place_file(src: Path, dest: Path, move: bool = False) -> None:
    """Place src at dest using move, hardlink (same filesystem), or copy fallback."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    if move:
        shutil.move(str(src), str(dest))
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def _extract_matching_members(tar_path: Path, mapping: dict[str, str], out_dir: Path) -> None:
    """Extract tar.bz2 members whose basename matches suffix predicates into normalized names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved: dict[str, Path] = {}
    with tarfile.open(tar_path, "r:bz2") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = Path(member.name).name
            for target_name, suffix in mapping.items():
                if target_name in resolved:
                    continue
                if name.endswith(suffix):
                    target_path = out_dir / target_name
                    with tf.extractfile(member) as src, open(target_path, "wb") as dst:
                        assert src is not None
                        shutil.copyfileobj(src, dst)
                    resolved[target_name] = target_path
                    break

    missing = [k for k in mapping if k not in resolved]
    if missing:
        raise RuntimeError(f"Archive {tar_path.name} missing expected files for: {missing}")


def extract_nllb_tokenizer_assets(
    tokenizer_json_path: Path,
    out_dir: Path,
    config_json_path: Path | None = None,
) -> dict[str, Path]:
    """Convert HuggingFace tokenizer.json into fast line-oriented vocab/merges assets for mobile."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tok_data = json.loads(tokenizer_json_path.read_text(encoding="utf-8"))
    model = tok_data.get("model", {})
    raw_vocab: dict[str, int] = dict(model.get("vocab", {}))
    for item in tok_data.get("added_tokens", []):
        raw_vocab[item["content"]] = int(item["id"])

    if not raw_vocab:
        raise ValueError("tokenizer.json has an empty vocabulary")

    max_id = max(raw_vocab.values())
    vocab_lines = ["<unk>"] * (max_id + 1)
    for token, idx in raw_vocab.items():
        if "\n" in token or "\r" in token:
            raise ValueError(f"Unsupported newline in vocab token ID {idx}: {token!r}")
        vocab_lines[idx] = token

    vocab_path = out_dir / "nllb_vocab.txt"
    vocab_path.write_text("\n".join(vocab_lines) + "\n", encoding="utf-8")

    merges_out: list[str] = []
    for merge in model.get("merges", []):
        if isinstance(merge, str):
            merges_out.append(merge)
        elif isinstance(merge, (list, tuple)) and len(merge) == 2:
            merges_out.append(f"{merge[0]} {merge[1]}")

    merges_path = out_dir / "nllb_merges.txt"
    merges_path.write_text("\n".join(merges_out) + "\n", encoding="utf-8")

    cfg = {}
    if config_json_path and config_json_path.exists():
        cfg = json.loads(config_json_path.read_text(encoding="utf-8"))

    lang_ids = {
        tok: int(idx)
        for tok, idx in raw_vocab.items()
        if len(tok) == 8 and "_" in tok and tok[:3].islower() and tok[4:].isalpha()
    }
    meta = {
        "bos_token_id": int(cfg.get("bos_token_id", raw_vocab.get("<s>", 0))),
        "pad_token_id": int(cfg.get("pad_token_id", raw_vocab.get("<pad>", 1))),
        "eos_token_id": int(cfg.get("eos_token_id", raw_vocab.get("</s>", 2))),
        "decoder_start_token_id": int(cfg.get("decoder_start_token_id", 2)),
        "unk_token_id": int(raw_vocab.get(model.get("unk_token", "<unk>"), 3)),
        "num_layers": int(cfg.get("decoder_layers", 12)),
        "num_heads": int(cfg.get("decoder_attention_heads", 16)),
        "head_dim": int(cfg.get("d_model", 1024)) // int(cfg.get("decoder_attention_heads", 16)),
        "vocab_size": len(vocab_lines),
        "max_length": 128,
        "lang_ids": lang_ids,
    }
    meta_path = out_dir / "nllb_meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"vocab": vocab_path, "merges": merges_path, "meta": meta_path}


def stage_models(stage_dir: Path, include_nllb: bool = True, clean_cache: bool = False) -> None:
    """Download (via shared cache) and stage mobile_models/ tree into stage_dir."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    vad_src = download_file(SILERO_VAD_URL, CACHE_DIR / "silero_vad.int8.onnx", min_bytes=50_000)
    _place_file(vad_src, stage_dir / "silero_vad.int8.onnx", move=clean_cache)

    whisper_dir = stage_dir / "whisper-medium"
    if not (
        (whisper_dir / "encoder.int8.onnx").exists()
        and (whisper_dir / "decoder.int8.onnx").exists()
        and (whisper_dir / "tokens.txt").exists()
    ):
        whisper_tar = download_file(
            WHISPER_MEDIUM_URL, CACHE_DIR / "sherpa-onnx-whisper-medium.tar.bz2", min_bytes=200_000_000
        )
        _extract_matching_members(
            whisper_tar,
            {
                "encoder.int8.onnx": "-encoder.int8.onnx",
                "decoder.int8.onnx": "-decoder.int8.onnx",
                "tokens.txt": "-tokens.txt",
            },
            whisper_dir,
        )
        if clean_cache and whisper_tar.exists():
            whisper_tar.unlink()

    piper_dir = stage_dir / "piper-en"
    if not (
        (piper_dir / "model.onnx").exists()
        and (piper_dir / "tokens.txt").exists()
        and (piper_dir / "lexicon.txt").exists()
    ):
        piper_tar = download_file(
            PIPER_EN_URL,
            CACHE_DIR / "vits-piper-en_US-lessac-medium-int8.tar.bz2",
            min_bytes=5_000_000,
        )
        _extract_matching_members(
            piper_tar,
            {
                "model.onnx": ".onnx",
                "tokens.txt": "tokens.txt",
            },
            piper_dir,
        )
        if clean_cache and piper_tar.exists():
            piper_tar.unlink()
        lex_src = download_file(LEXICON_EN_URL, CACHE_DIR / "lexicon-en-us.txt", min_bytes=1_000_000)
        _place_file(lex_src, piper_dir / "lexicon.txt", move=clean_cache)

    if include_nllb:
        nllb_dir = stage_dir / "nllb"
        nllb_cache = CACHE_DIR / "nllb"
        enc = download_file(
            NLLB_FILES["encoder_model_quantized.onnx"],
            nllb_cache / "encoder_model_quantized.onnx",
            min_bytes=100_000_000,
        )
        dec = download_file(
            NLLB_FILES["decoder_model_merged_quantized.onnx"],
            nllb_cache / "decoder_model_merged_quantized.onnx",
            min_bytes=100_000_000,
        )
        tok = download_file(NLLB_FILES["tokenizer.json"], nllb_cache / "tokenizer.json", min_bytes=1_000_000)
        cfg = download_file(NLLB_FILES["config.json"], nllb_cache / "config.json", min_bytes=200)
        nllb_dir.mkdir(parents=True, exist_ok=True)
        _place_file(enc, nllb_dir / "encoder_model_quantized.onnx", move=clean_cache)
        _place_file(dec, nllb_dir / "decoder_model_merged_quantized.onnx", move=clean_cache)
        extract_nllb_tokenizer_assets(tok, nllb_dir, cfg)
        if clean_cache:
            shutil.rmtree(nllb_cache, ignore_errors=True)

    if clean_cache and CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare offline AI assets for Android and iOS builds.")
    parser.add_argument("--platform", choices=["android", "ios", "both"], default="both")
    parser.add_argument("--skip-nllb", action="store_true", help="Skip downloading large NLLB-200 ONNX files.")
    parser.add_argument(
        "--clean-cache",
        action="store_true",
        help="Remove temporary download cache as files are staged (saves ~1.2 GB on CI runners).",
    )
    args = parser.parse_args()

    if args.platform in ("android", "both"):
        aar_dest = ROOT / "android" / "app" / "libs" / "sherpa-onnx-static-link-onnxruntime.aar"
        download_file(SHERPA_AAR_URL, aar_dest, min_bytes=10_000_000)
        android_assets = ROOT / "android" / "app" / "src" / "main" / "assets" / "mobile_models"
        stage_models(
            android_assets,
            include_nllb=not args.skip_nllb,
            clean_cache=args.clean_cache and args.platform == "android",
        )

    if args.platform in ("ios", "both"):
        ios_assets = ROOT / "ios" / "Sources" / "Resources" / "mobile_models"
        stage_models(
            ios_assets,
            include_nllb=not args.skip_nllb,
            clean_cache=args.clean_cache,
        )

    print("Mobile AI models prepared successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
