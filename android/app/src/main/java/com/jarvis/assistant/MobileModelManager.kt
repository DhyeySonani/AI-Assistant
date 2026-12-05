package com.jarvis.assistant

import android.content.Context
import android.content.res.AssetManager
import java.io.File
import java.io.FileOutputStream

object MobileModelManager {
    private const val ASSET_ROOT = "mobile_models"

    fun hasSpeechModels(context: Context): Boolean {
        val am = context.assets
        return assetExists(am, "$ASSET_ROOT/silero_vad.int8.onnx") &&
            assetExists(am, "$ASSET_ROOT/whisper-medium/encoder.int8.onnx") &&
            assetExists(am, "$ASSET_ROOT/whisper-medium/decoder.int8.onnx") &&
            assetExists(am, "$ASSET_ROOT/whisper-medium/tokens.txt")
    }

    fun hasPiperModels(context: Context): Boolean {
        val am = context.assets
        return assetExists(am, "$ASSET_ROOT/piper-en/model.onnx") &&
            assetExists(am, "$ASSET_ROOT/piper-en/tokens.txt") &&
            assetExists(am, "$ASSET_ROOT/piper-en/lexicon.txt")
    }

    fun hasNllbModels(context: Context): Boolean {
        val am = context.assets
        return assetExists(am, "$ASSET_ROOT/nllb/encoder_model_quantized.onnx") &&
            assetExists(am, "$ASSET_ROOT/nllb/decoder_model_merged_quantized.onnx") &&
            assetExists(am, "$ASSET_ROOT/nllb/nllb_vocab.txt") &&
            assetExists(am, "$ASSET_ROOT/nllb/nllb_merges.txt")
    }

    fun assetExists(am: AssetManager, path: String): Boolean {
        return try {
            am.openFd(path).use { it.length > 0 }
        } catch (_: Exception) {
            try {
                am.open(path).use { true }
            } catch (_: Exception) {
                false
            }
        }
    }

    /**
     * Stream large NLLB ONNX graphs from APK assets to filesDir once so native C++ ONNX Runtime
     * can open them by filesystem path without allocating 450+ MB on the JVM heap.
     */
    fun ensureNllbExtracted(context: Context, onProgress: ((String) -> Unit)? = null): File {
        val outDir = File(context.filesDir, "$ASSET_ROOT/nllb")
        if (!outDir.exists()) {
            outDir.mkdirs()
        }
        val onnxFiles = listOf(
            "encoder_model_quantized.onnx",
            "decoder_model_merged_quantized.onnx",
        )
        for (name in onnxFiles) {
            val assetPath = "$ASSET_ROOT/nllb/$name"
            val dest = File(outDir, name)
            val expectedLen = try {
                context.assets.openFd(assetPath).use { it.length }
            } catch (_: Exception) {
                -1L
            }
            if (dest.exists() && expectedLen > 0 && dest.length() == expectedLen) {
                continue
            }
            onProgress?.invoke("Preparing offline NLLB model ($name)...")
            val tmp = File(outDir, "$name.tmp")
            context.assets.open(assetPath).use { input ->
                FileOutputStream(tmp).use { output ->
                    val buf = ByteArray(1024 * 1024)
                    while (true) {
                        val read = input.read(buf)
                        if (read <= 0) break
                        output.write(buf, 0, read)
                    }
                    output.flush()
                }
            }
            if (dest.exists()) dest.delete()
            if (!tmp.renameTo(dest)) {
                tmp.copyTo(dest, overwrite = true)
                tmp.delete()
            }
        }
        return outDir
    }
}
