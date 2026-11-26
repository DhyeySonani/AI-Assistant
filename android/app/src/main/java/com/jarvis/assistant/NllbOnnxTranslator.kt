package com.jarvis.assistant

import ai.onnxruntime.OnnxJavaType
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.Normalizer

class NllbOnnxTranslator(private val context: Context) {
    private val lock = Any()
    @Volatile
    private var initialized = false

    private var env: OrtEnvironment? = null
    private var encoderSession: OrtSession? = null
    private var decoderSession: OrtSession? = null

    private var idToToken: Array<String> = emptyArray()
    private val tokenToId = HashMap<String, Int>(262144)
    private val mergeRanks = HashMap<String, Int>(524288)
    private val langIds = HashMap<String, Int>(256)
    private val specialIds = HashSet<Int>(256)

    private var bosId = 0
    private var padId = 1
    private var eosId = 2
    private var unkId = 3
    private var decoderStartId = 2
    private var numLayers = 12
    private var numHeads = 16
    private var headDim = 64
    private var maxLength = 128

    fun ensureInitialized(onProgress: ((String) -> Unit)? = null) {
        if (initialized) return
        synchronized(lock) {
            if (initialized) return
            val nllbDir = MobileModelManager.ensureNllbExtracted(context, onProgress)
            onProgress?.invoke("Loading NLLB-200 tokenizer & ONNX sessions...")

            val metaJson = context.assets.open("mobile_models/nllb/nllb_meta.json").use { stream ->
                JSONObject(stream.bufferedReader(Charsets.UTF_8).readText())
            }
            bosId = metaJson.optInt("bos_token_id", 0)
            padId = metaJson.optInt("pad_token_id", 1)
            eosId = metaJson.optInt("eos_token_id", 2)
            decoderStartId = metaJson.optInt("decoder_start_token_id", 2)
            unkId = metaJson.optInt("unk_token_id", 3)
            numLayers = metaJson.optInt("num_layers", 12)
            numHeads = metaJson.optInt("num_heads", 16)
            headDim = metaJson.optInt("head_dim", 64)
            maxLength = metaJson.optInt("max_length", 128)

            specialIds.clear()
            specialIds.add(bosId)
            specialIds.add(padId)
            specialIds.add(eosId)
            specialIds.add(unkId)

            val langObj = metaJson.optJSONObject("lang_ids")
            langIds.clear()
            if (langObj != null) {
                val keys = langObj.keys()
                while (keys.hasNext()) {
                    val code = keys.next()
                    val tid = langObj.getInt(code)
                    langIds[code] = tid
                    specialIds.add(tid)
                }
            }

            val vocabList = ArrayList<String>(metaJson.optInt("vocab_size", 256204))
            tokenToId.clear()
            context.assets.open("mobile_models/nllb/nllb_vocab.txt").use { stream ->
                BufferedReader(InputStreamReader(stream, Charsets.UTF_8), 65536).use { reader ->
                    var idx = 0
                    while (true) {
                        val line = reader.readLine() ?: break
                        vocabList.add(line)
                        tokenToId[line] = idx
                        idx++
                    }
                }
            }
            idToToken = vocabList.toTypedArray()

            mergeRanks.clear()
            context.assets.open("mobile_models/nllb/nllb_merges.txt").use { stream ->
                BufferedReader(InputStreamReader(stream, Charsets.UTF_8), 65536).use { reader ->
                    var rank = 0
                    while (true) {
                        val line = reader.readLine() ?: break
                        val sp = line.indexOf(' ')
                        if (sp > 0) {
                            mergeRanks["${line.substring(0, sp)}\t${line.substring(sp + 1)}"] = rank
                            rank++
                        }
                    }
                }
            }

            val ortEnv = OrtEnvironment.getEnvironment()
            val opts = OrtSession.SessionOptions().apply {
                setIntraOpNumThreads(2)
                setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            }
            encoderSession = ortEnv.createSession(
                "${nllbDir.absolutePath}/encoder_model_quantized.onnx",
                opts
            )
            decoderSession = ortEnv.createSession(
                "${nllbDir.absolutePath}/decoder_model_merged_quantized.onnx",
                opts
            )
            opts.close()
            env = ortEnv
            initialized = true
        }
    }

    fun translate(
        text: String,
        srcLang: String = "eng_Latn",
        tgtLang: String = "hin_Deva",
        onProgress: ((String) -> Unit)? = null,
    ): String {
        val clean = text.trim()
        if (clean.isEmpty()) return ""
        ensureInitialized(onProgress)
        synchronized(lock) {
            val ortEnv = env ?: throw IllegalStateException("ORT environment unavailable")
            val enc = encoderSession ?: throw IllegalStateException("NLLB encoder not loaded")
            val dec = decoderSession ?: throw IllegalStateException("NLLB decoder not loaded")

            val srcTokenId = langIds[srcLang] ?: langIds["eng_Latn"] ?: 256047
            val tgtTokenId = langIds[tgtLang]
                ?: throw IllegalArgumentException("Unsupported NLLB target language: $tgtLang")

            val inputIds = encode(clean, srcTokenId)
            val seqLen = inputIds.size.toLong()
            val attnArr = LongArray(inputIds.size) { 1L }

            val encInputTensor = makeInt64Tensor(ortEnv, inputIds, longArrayOf(1L, seqLen))
            val encAttnTensor = makeInt64Tensor(ortEnv, attnArr, longArrayOf(1L, seqLen))
            val encOutputs: OrtSession.Result
            val encHiddenData: FloatArray
            val encHiddenShape: LongArray
            try {
                encOutputs = enc.run(
                    mapOf(
                        "input_ids" to encInputTensor,
                        "attention_mask" to encAttnTensor,
                    )
                )
                try {
                    val hiddenTensor = encOutputs.get(0) as OnnxTensor
                    encHiddenShape = hiddenTensor.info.shape
                    val fb = hiddenTensor.floatBuffer
                    encHiddenData = FloatArray(fb.remaining())
                    fb.get(encHiddenData)
                } finally {
                    encOutputs.close()
                }
            } finally {
                encInputTensor.close()
                encAttnTensor.close()
            }

            // Initialize empty KV cache [1, 16, 0, 64]
            val pastTensors = HashMap<String, Pair<FloatArray, LongArray>>(numLayers * 4)
            val emptyShape = longArrayOf(1L, numHeads.toLong(), 0L, headDim.toLong())
            val emptyArr = FloatArray(0)
            for (l in 0 until numLayers) {
                pastTensors["past_key_values.$l.decoder.key"] = emptyArr to emptyShape
                pastTensors["past_key_values.$l.decoder.value"] = emptyArr to emptyShape
                pastTensors["past_key_values.$l.encoder.key"] = emptyArr to emptyShape
                pastTensors["past_key_values.$l.encoder.value"] = emptyArr to emptyShape
            }

            val outputTokens = ArrayList<Int>(32)
            var currentToken = decoderStartId

            for (step in 0 until maxLength) {
                val feeds = HashMap<String, OnnxTensor>(numLayers * 4 + 4)
                try {
                    feeds["encoder_attention_mask"] =
                        makeInt64Tensor(ortEnv, attnArr, longArrayOf(1L, seqLen))
                    feeds["input_ids"] =
                        makeInt64Tensor(ortEnv, longArrayOf(currentToken.toLong()), longArrayOf(1L, 1L))
                    feeds["encoder_hidden_states"] =
                        makeFloat32Tensor(ortEnv, encHiddenData, encHiddenShape)
                    feeds["use_cache_branch"] =
                        makeBoolTensor(ortEnv, step > 0)
                    for ((k, v) in pastTensors) {
                        feeds[k] = makeFloat32Tensor(ortEnv, v.first, v.second)
                    }

                    val stepOut = dec.run(feeds)
                    try {
                        var logitsBestId = eosId
                        for ((name, value) in stepOut) {
                            val tensor = value as OnnxTensor
                            if (name == "logits") {
                                val shape = tensor.info.shape
                                val vocabSize = shape[shape.size - 1].toInt()
                                val fb = tensor.floatBuffer
                                val total = fb.remaining()
                                val start = total - vocabSize
                                var bestIdx = 0
                                var bestVal = Float.NEGATIVE_INFINITY
                                for (i in 0 until vocabSize) {
                                    val v = fb.get(start + i)
                                    if (v > bestVal) {
                                        bestVal = v
                                        bestIdx = i
                                    }
                                }
                                logitsBestId = bestIdx
                            } else if (name.startsWith("present.")) {
                                val pkey = "past_key_values." + name.substring("present.".length)
                                if (!pkey.contains(".encoder.") || step == 0) {
                                    val fb = tensor.floatBuffer
                                    val arr = FloatArray(fb.remaining())
                                    fb.get(arr)
                                    pastTensors[pkey] = arr to tensor.info.shape
                                }
                            }
                        }

                        if (step == 0) {
                            currentToken = tgtTokenId
                        } else {
                            if (logitsBestId == eosId) break
                            outputTokens.add(logitsBestId)
                            currentToken = logitsBestId
                        }
                    } finally {
                        stepOut.close()
                    }
                } finally {
                    for (t in feeds.values) {
                        t.close()
                    }
                }
            }

            return decode(outputTokens)
        }
    }

    fun unload() {
        synchronized(lock) {
            encoderSession?.close()
            decoderSession?.close()
            encoderSession = null
            decoderSession = null
            initialized = false
        }
    }

    private fun encode(text: String, srcLangId: Int): LongArray {
        val norm = Normalizer.normalize(text.trim(), Normalizer.Form.NFKC)
            .replace(Regex(" {2,}"), " ")
        val ids = ArrayList<Long>(norm.length + 4)
        ids.add(srcLangId.toLong())
        if (norm.isNotEmpty()) {
            val meta = "▁" + norm.replace(' ', '▁')
            for (piece in bpeWord(meta)) {
                val id = tokenToId[piece]
                if (id != null) {
                    ids.add(id.toLong())
                } else {
                    val bytes = piece.toByteArray(Charsets.UTF_8)
                    if (bytes.isEmpty()) {
                        ids.add(unkId.toLong())
                    } else {
                        for (b in bytes) {
                            val btok = String.format("<0x%02X>", b.toInt() and 0xFF)
                            ids.add((tokenToId[btok] ?: unkId).toLong())
                        }
                    }
                }
            }
        }
        ids.add(eosId.toLong())
        return ids.toLongArray()
    }

    private fun bpeWord(input: String): List<String> {
        val word = ArrayList<String>(input.length)
        var offset = 0
        while (offset < input.length) {
            val cp = input.codePointAt(offset)
            val len = Character.charCount(cp)
            word.add(input.substring(offset, offset + len))
            offset += len
        }
        if (word.size <= 1) return word

        while (word.size > 1) {
            var bestRank = Int.MAX_VALUE
            var bestFirst = ""
            var bestSecond = ""
            var found = false
            for (i in 0 until word.size - 1) {
                val rank = mergeRanks["${word[i]}\t${word[i + 1]}"]
                if (rank != null && rank < bestRank) {
                    bestRank = rank
                    bestFirst = word[i]
                    bestSecond = word[i + 1]
                    found = true
                }
            }
            if (!found) break

            val merged = ArrayList<String>(word.size)
            var i = 0
            while (i < word.size) {
                if (i + 1 < word.size && word[i] == bestFirst && word[i + 1] == bestSecond) {
                    merged.add(bestFirst + bestSecond)
                    i += 2
                } else {
                    merged.add(word[i])
                    i += 1
                }
            }
            word.clear()
            word.addAll(merged)
        }
        return word
    }

    private fun decode(ids: List<Int>): String {
        val sb = StringBuilder()
        val byteBuf = ArrayList<Byte>()
        fun flushBytes() {
            if (byteBuf.isNotEmpty()) {
                sb.append(String(byteBuf.toByteArray(), Charsets.UTF_8))
                byteBuf.clear()
            }
        }
        for (id in ids) {
            if (specialIds.contains(id)) continue
            if (id < 0 || id >= idToToken.size) continue
            val tok = idToToken[id]
            if (tok.length == 6 && tok.startsWith("<0x") && tok.endsWith(">")) {
                val parsed = tok.substring(3, 5).toIntOrNull(16)
                if (parsed != null) {
                    byteBuf.add(parsed.toByte())
                    continue
                }
            }
            flushBytes()
            sb.append(tok)
        }
        flushBytes()
        return sb.toString().replace('▁', ' ').trim()
    }

    private fun makeInt64Tensor(env: OrtEnvironment, data: LongArray, shape: LongArray): OnnxTensor {
        val buf = ByteBuffer.allocateDirect(data.size * 8)
            .order(ByteOrder.nativeOrder())
            .asLongBuffer()
        buf.put(data)
        buf.rewind()
        return OnnxTensor.createTensor(env, buf, shape)
    }

    private fun makeFloat32Tensor(env: OrtEnvironment, data: FloatArray, shape: LongArray): OnnxTensor {
        val buf = ByteBuffer.allocateDirect(data.size * 4)
            .order(ByteOrder.nativeOrder())
            .asFloatBuffer()
        if (data.isNotEmpty()) buf.put(data)
        buf.rewind()
        return OnnxTensor.createTensor(env, buf, shape)
    }

    private fun makeBoolTensor(env: OrtEnvironment, value: Boolean): OnnxTensor {
        val buf = ByteBuffer.allocateDirect(1).order(ByteOrder.nativeOrder())
        buf.put(if (value) 1.toByte() else 0.toByte())
        buf.rewind()
        return OnnxTensor.createTensor(env, buf, longArrayOf(1L), OnnxJavaType.BOOL)
    }
}
