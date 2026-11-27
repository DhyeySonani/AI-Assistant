import Foundation
import onnxruntime

public final class NllbOnnxTranslator {
    private let lock = NSLock()
    private var initialized = false

    private var api: UnsafePointer<OrtApi>?
    private var env: OpaquePointer?
    private var memInfo: OpaquePointer?
    private var encoderSession: OpaquePointer?
    private var decoderSession: OpaquePointer?

    private var idToToken: [String] = []
    private var tokenToId: [String: Int] = [:]
    private var mergeRanks: [String: Int] = [:]
    private var langIds: [String: Int] = [:]
    private var specialIds: Set<Int> = []

    private var bosId = 0
    private var padId = 1
    private var eosId = 2
    private var unkId = 3
    private var decoderStartId = 2
    private var numLayers = 12
    private var numHeads = 16
    private var headDim = 64
    private var maxLength = 128

    public init() {}

    deinit {
        unload()
    }

    private final class PinnedTensor {
        let value: OpaquePointer
        private let buffer: UnsafeMutableRawPointer
        private let api: UnsafePointer<OrtApi>

        init(
            api: UnsafePointer<OrtApi>,
            memInfo: OpaquePointer,
            byteData: UnsafeRawPointer?,
            byteCount: Int,
            shape: [Int64],
            type: ONNXTensorElementDataType
        ) throws {
            self.api = api
            let allocBytes = max(byteCount, 8)
            self.buffer = UnsafeMutableRawPointer.allocate(byteCount: allocBytes, alignment: 8)
            if let src = byteData, byteCount > 0 {
                self.buffer.copyMemory(from: src, byteCount: byteCount)
            } else {
                self.buffer.initializeMemory(as: UInt8.self, repeating: 0, count: allocBytes)
            }

            var valPtr: OpaquePointer?
            let st: OpaquePointer? = shape.withUnsafeBufferPointer { shapeBuf in
                api.pointee.CreateTensorWithDataAsOrtValue(
                    memInfo,
                    self.buffer,
                    byteCount,
                    shapeBuf.baseAddress,
                    shape.count,
                    type,
                    &valPtr
                )
            }
            if let st {
                self.buffer.deallocate()
                let msg = api.pointee.GetErrorMessage(st).map { String(cString: $0) } ?? "CreateTensor failed"
                api.pointee.ReleaseStatus(st)
                throw NSError(domain: "NllbOnnx", code: 2, userInfo: [NSLocalizedDescriptionKey: msg])
            }
            guard let unwrapped = valPtr else {
                self.buffer.deallocate()
                throw NSError(domain: "NllbOnnx", code: 3, userInfo: [NSLocalizedDescriptionKey: "Null OrtValue"])
            }
            self.value = unwrapped
        }

        deinit {
            api.pointee.ReleaseValue(value)
            buffer.deallocate()
        }
    }

    public func ensureInitialized(onProgress: ((String) -> Void)? = nil) throws {
        lock.lock()
        defer { lock.unlock() }
        if initialized { return }

        guard let encURL = MobileModelPaths.fileURL("nllb/encoder_model_quantized.onnx"),
              let decURL = MobileModelPaths.fileURL("nllb/decoder_model_merged_quantized.onnx"),
              let vocabURL = MobileModelPaths.fileURL("nllb/nllb_vocab.txt"),
              let mergesURL = MobileModelPaths.fileURL("nllb/nllb_merges.txt") else {
            throw NSError(
                domain: "NllbOnnx",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "Bundled NLLB-200 ONNX assets not found."]
            )
        }

        onProgress?("Loading NLLB-200 tokenizer & ONNX sessions...")
        if let metaURL = MobileModelPaths.fileURL("nllb/nllb_meta.json"),
           let metaData = try? Data(contentsOf: metaURL),
           let meta = try? JSONSerialization.jsonObject(with: metaData) as? [String: Any] {
            bosId = (meta["bos_token_id"] as? Int) ?? 0
            padId = (meta["pad_token_id"] as? Int) ?? 1
            eosId = (meta["eos_token_id"] as? Int) ?? 2
            decoderStartId = (meta["decoder_start_token_id"] as? Int) ?? 2
            unkId = (meta["unk_token_id"] as? Int) ?? 3
            numLayers = (meta["num_layers"] as? Int) ?? 12
            numHeads = (meta["num_heads"] as? Int) ?? 16
            headDim = (meta["head_dim"] as? Int) ?? 64
            maxLength = (meta["max_length"] as? Int) ?? 128
            if let langs = meta["lang_ids"] as? [String: Int] {
                langIds = langs
            }
        }

        specialIds = Set([bosId, padId, eosId, unkId])
        for (_, tid) in langIds {
            specialIds.insert(tid)
        }

        let vocabRaw = try String(contentsOf: vocabURL, encoding: .utf8)
        let vocabLines = vocabRaw.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        idToToken = vocabLines
        tokenToId.reserveCapacity(vocabLines.count)
        for (idx, tok) in vocabLines.enumerated() where !tok.isEmpty || idx < 4 {
            tokenToId[tok] = idx
        }

        let mergesRaw = try String(contentsOf: mergesURL, encoding: .utf8)
        mergeRanks.reserveCapacity(520_000)
        var rank = 0
        for lineSub in mergesRaw.split(separator: "\n") {
            let line = String(lineSub)
            if let sp = line.firstIndex(of: " ") {
                let left = String(line[..<sp])
                let right = String(line[line.index(after: sp)...])
                mergeRanks["\(left)\t\(right)"] = rank
                rank += 1
            }
        }

        guard let base = OrtGetApiBase(), let ortApi = base.pointee.GetApi(UInt32(ORT_API_VERSION)) else {
            throw NSError(domain: "NllbOnnx", code: 4, userInfo: [NSLocalizedDescriptionKey: "OrtGetApi failed"])
        }
        api = ortApi

        var envPtr: OpaquePointer?
        try checkStatus(ortApi, ortApi.pointee.CreateEnv(ORT_LOGGING_LEVEL_WARNING, "JarvisNLLB", &envPtr))
        env = envPtr

        var memPtr: OpaquePointer?
        try checkStatus(ortApi, ortApi.pointee.CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &memPtr))
        memInfo = memPtr

        var optsPtr: OpaquePointer?
        try checkStatus(ortApi, ortApi.pointee.CreateSessionOptions(&optsPtr))
        defer {
            if let optsPtr { ortApi.pointee.ReleaseSessionOptions(optsPtr) }
        }
        if let optsPtr {
            try checkStatus(ortApi, ortApi.pointee.SetIntraOpNumThreads(optsPtr, 2))
            try checkStatus(ortApi, ortApi.pointee.SetSessionGraphOptimizationLevel(optsPtr, ORT_ENABLE_ALL))
        }

        var encPtr: OpaquePointer?
        try encURL.path.withCString { cPath in
            try checkStatus(ortApi, ortApi.pointee.CreateSession(envPtr, cPath, optsPtr, &encPtr))
        }
        encoderSession = encPtr

        var decPtr: OpaquePointer?
        try decURL.path.withCString { cPath in
            try checkStatus(ortApi, ortApi.pointee.CreateSession(envPtr, cPath, optsPtr, &decPtr))
        }
        decoderSession = decPtr

        initialized = true
    }

    public func translate(
        _ text: String,
        srcLang: String = "eng_Latn",
        tgtLang: String = "hin_Deva",
        onProgress: ((String) -> Void)? = nil
    ) throws -> String {
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if clean.isEmpty { return "" }
        try ensureInitialized(onProgress: onProgress)

        lock.lock()
        defer { lock.unlock() }

        guard let ortApi = api, let memInfo, let enc = encoderSession, let dec = decoderSession else {
            throw NSError(domain: "NllbOnnx", code: 5, userInfo: [NSLocalizedDescriptionKey: "ORT sessions unavailable"])
        }

        let srcTokenId = langIds[srcLang] ?? langIds["eng_Latn"] ?? 256047
        guard let tgtTokenId = langIds[tgtLang] else {
            throw NSError(
                domain: "NllbOnnx",
                code: 6,
                userInfo: [NSLocalizedDescriptionKey: "Unsupported target language \(tgtLang)"]
            )
        }

        let inputIds = encode(clean, srcLangId: srcTokenId)
        let seqLen = Int64(inputIds.count)
        let attnMask = [Int64](repeating: 1, count: inputIds.count)

        let encInTensor = try inputIds.withUnsafeBytes { raw in
            try PinnedTensor(
                api: ortApi,
                memInfo: memInfo,
                byteData: raw.baseAddress,
                byteCount: raw.count,
                shape: [1, seqLen],
                type: ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64
            )
        }
        let encAttnTensor = try attnMask.withUnsafeBytes { raw in
            try PinnedTensor(
                api: ortApi,
                memInfo: memInfo,
                byteData: raw.baseAddress,
                byteCount: raw.count,
                shape: [1, seqLen],
                type: ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64
            )
        }

        let encOutputs = try runSession(
            ortApi,
            session: enc,
            inputs: [("input_ids", encInTensor), ("attention_mask", encAttnTensor)],
            outputNames: ["last_hidden_state"]
        )
        defer {
            for val in encOutputs where val != nil {
                ortApi.pointee.ReleaseValue(val)
            }
        }
        guard let hiddenVal = encOutputs.first ?? nil else {
            throw NSError(domain: "NllbOnnx", code: 7, userInfo: [NSLocalizedDescriptionKey: "Missing encoder output"])
        }
        let (encHiddenData, encHiddenShape) = try extractFloatArray(ortApi, value: hiddenVal)

        var pastBuffers: [String: ([Float], [Int64])] = [:]
        let emptyShape: [Int64] = [1, Int64(numHeads), 0, Int64(headDim)]
        for layer in 0..<numLayers {
            pastBuffers["past_key_values.\(layer).decoder.key"] = ([], emptyShape)
            pastBuffers["past_key_values.\(layer).decoder.value"] = ([], emptyShape)
            pastBuffers["past_key_values.\(layer).encoder.key"] = ([], emptyShape)
            pastBuffers["past_key_values.\(layer).encoder.value"] = ([], emptyShape)
        }

        var decOutputNames = ["logits"]
        for layer in 0..<numLayers {
            decOutputNames.append("present.\(layer).decoder.key")
            decOutputNames.append("present.\(layer).decoder.value")
            decOutputNames.append("present.\(layer).encoder.key")
            decOutputNames.append("present.\(layer).encoder.value")
        }

        var generated: [Int] = []
        var currentToken = decoderStartId

        for step in 0..<maxLength {
            var namedInputs: [(String, PinnedTensor)] = []
            namedInputs.reserveCapacity(numLayers * 4 + 4)

            namedInputs.append(("encoder_attention_mask", try attnMask.withUnsafeBytes { raw in
                try PinnedTensor(
                    api: ortApi,
                    memInfo: memInfo,
                    byteData: raw.baseAddress,
                    byteCount: raw.count,
                    shape: [1, seqLen],
                    type: ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64
                )
            }))

            let curArr = [Int64(currentToken)]
            namedInputs.append(("input_ids", try curArr.withUnsafeBytes { raw in
                try PinnedTensor(
                    api: ortApi,
                    memInfo: memInfo,
                    byteData: raw.baseAddress,
                    byteCount: raw.count,
                    shape: [1, 1],
                    type: ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64
                )
            }))

            namedInputs.append(("encoder_hidden_states", try encHiddenData.withUnsafeBytes { raw in
                try PinnedTensor(
                    api: ortApi,
                    memInfo: memInfo,
                    byteData: raw.baseAddress,
                    byteCount: raw.count,
                    shape: encHiddenShape,
                    type: ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT
                )
            }))

            let useCacheByte: [UInt8] = [step > 0 ? 1 : 0]
            namedInputs.append(("use_cache_branch", try useCacheByte.withUnsafeBytes { raw in
                try PinnedTensor(
                    api: ortApi,
                    memInfo: memInfo,
                    byteData: raw.baseAddress,
                    byteCount: raw.count,
                    shape: [1],
                    type: ONNX_TENSOR_ELEMENT_DATA_TYPE_BOOL
                )
            }))

            for (name, bufTuple) in pastBuffers {
                let tensor = try bufTuple.0.withUnsafeBytes { raw in
                    try PinnedTensor(
                        api: ortApi,
                        memInfo: memInfo,
                        byteData: raw.baseAddress,
                        byteCount: raw.count,
                        shape: bufTuple.1,
                        type: ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT
                    )
                }
                namedInputs.append((name, tensor))
            }

            let stepOutputs = try runSession(
                ortApi,
                session: dec,
                inputs: namedInputs,
                outputNames: decOutputNames
            )
            defer {
                for val in stepOutputs where val != nil {
                    ortApi.pointee.ReleaseValue(val)
                }
            }

            guard let logitsVal = stepOutputs[0] else {
                throw NSError(domain: "NllbOnnx", code: 8, userInfo: [NSLocalizedDescriptionKey: "Missing logits"])
            }
            let (logitsArr, logitsShape) = try extractFloatArray(ortApi, value: logitsVal)
            let vocabSize = Int(logitsShape.last ?? Int64(idToToken.count))
            let start = max(0, logitsArr.count - vocabSize)
            var bestId = eosId
            var bestScore = -Float.infinity
            for idx in 0..<vocabSize {
                let s = logitsArr[start + idx]
                if s > bestScore {
                    bestScore = s
                    bestId = idx
                }
            }

            for outIdx in 1..<decOutputNames.count {
                let presentName = decOutputNames[outIdx]
                let suffix = String(presentName.dropFirst("present.".count))
                let pastName = "past_key_values.\(suffix)"
                if !pastName.contains(".encoder.") || step == 0, let outVal = stepOutputs[outIdx] {
                    pastBuffers[pastName] = try extractFloatArray(ortApi, value: outVal)
                }
            }

            if step == 0 {
                currentToken = tgtTokenId
            } else {
                if bestId == eosId { break }
                generated.append(bestId)
                currentToken = bestId
            }
        }

        return decode(generated)
    }

    public func unload() {
        lock.lock()
        defer { lock.unlock() }
        if let ortApi = api {
            if let decoderSession { ortApi.pointee.ReleaseSession(decoderSession) }
            if let encoderSession { ortApi.pointee.ReleaseSession(encoderSession) }
            if let memInfo { ortApi.pointee.ReleaseMemoryInfo(memInfo) }
            if let env { ortApi.pointee.ReleaseEnv(env) }
        }
        decoderSession = nil
        encoderSession = nil
        memInfo = nil
        env = nil
        initialized = false
    }

    private func encode(_ text: String, srcLangId: Int) -> [Int64] {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let nfkc = trimmed.precomposedStringWithCompatibilityMapping
        let collapsed = nfkc.replacingOccurrences(of: " {2,}", with: " ", options: .regularExpression)
        var ids: [Int64] = [Int64(srcLangId)]
        if !collapsed.isEmpty {
            let meta = "▁" + collapsed.replacingOccurrences(of: " ", with: "▁")
            for piece in bpeWord(meta) {
                if let tid = tokenToId[piece] {
                    ids.append(Int64(tid))
                } else {
                    let bytes = Array(piece.utf8)
                    if bytes.isEmpty {
                        ids.append(Int64(unkId))
                    } else {
                        for b in bytes {
                            let hex = String(format: "<0x%02X>", b)
                            ids.append(Int64(tokenToId[hex] ?? unkId))
                        }
                    }
                }
            }
        }
        ids.append(Int64(eosId))
        return ids
    }

    private func bpeWord(_ input: String) -> [String] {
        var word = input.unicodeScalars.map { String($0) }
        if word.count <= 1 { return word }

        while word.count > 1 {
            var bestRank = Int.max
            var bestLeft = ""
            var bestRight = ""
            var found = false
            for i in 0..<(word.count - 1) {
                if let r = mergeRanks["\(word[i])\t\(word[i + 1])"], r < bestRank {
                    bestRank = r
                    bestLeft = word[i]
                    bestRight = word[i + 1]
                    found = true
                }
            }
            if !found { break }

            var merged: [String] = []
            merged.reserveCapacity(word.count)
            var i = 0
            while i < word.count {
                if i + 1 < word.count && word[i] == bestLeft && word[i + 1] == bestRight {
                    merged.append(bestLeft + bestRight)
                    i += 2
                } else {
                    merged.append(word[i])
                    i += 1
                }
            }
            word = merged
        }
        return word
    }

    private func decode(_ ids: [Int]) -> String {
        var out = ""
        var byteBuf: [UInt8] = []
        func flushBytes() {
            if !byteBuf.isEmpty {
                out.append(String(decoding: byteBuf, as: UTF8.self))
                byteBuf.removeAll(keepingCapacity: true)
            }
        }
        for tid in ids {
            if specialIds.contains(tid) { continue }
            guard tid >= 0 && tid < idToToken.count else { continue }
            let tok = idToToken[tid]
            if tok.count == 6, tok.hasPrefix("<0x"), tok.hasSuffix(">") {
                let start = tok.index(tok.startIndex, offsetBy: 3)
                let end = tok.index(start, offsetBy: 2)
                if let byteVal = UInt8(tok[start..<end], radix: 16) {
                    byteBuf.append(byteVal)
                    continue
                }
            }
            flushBytes()
            out.append(tok)
        }
        flushBytes()
        return out.replacingOccurrences(of: "▁", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func checkStatus(_ api: UnsafePointer<OrtApi>, _ status: OpaquePointer?) throws {
        if let status {
            let msg = api.pointee.GetErrorMessage(status).map { String(cString: $0) } ?? "ORT error"
            api.pointee.ReleaseStatus(status)
            throw NSError(domain: "NllbOnnx", code: 9, userInfo: [NSLocalizedDescriptionKey: msg])
        }
    }

    private func runSession(
        _ api: UnsafePointer<OrtApi>,
        session: OpaquePointer,
        inputs: [(String, PinnedTensor)],
        outputNames: [String]
    ) throws -> [OpaquePointer?] {
        let cInNames = inputs.map { strdup($0.0)! }
        let cOutNames = outputNames.map { strdup($0)! }
        defer {
            cInNames.forEach { free($0) }
            cOutNames.forEach { free($0) }
        }
        let inNamePtrs: [UnsafePointer<CChar>?] = cInNames.map { UnsafePointer($0) }
        let outNamePtrs: [UnsafePointer<CChar>?] = cOutNames.map { UnsafePointer($0) }
        let inValues: [OpaquePointer?] = inputs.map { $0.1.value }
        var outValues = [OpaquePointer?](repeating: nil, count: outputNames.count)

        let st: OpaquePointer? = inNamePtrs.withUnsafeBufferPointer { inN in
            inValues.withUnsafeBufferPointer { inV in
                outNamePtrs.withUnsafeBufferPointer { outN in
                    outValues.withUnsafeMutableBufferPointer { outV in
                        api.pointee.Run(
                            session,
                            nil,
                            inN.baseAddress,
                            inV.baseAddress,
                            inputs.count,
                            outN.baseAddress,
                            outputNames.count,
                            outV.baseAddress
                        )
                    }
                }
            }
        }
        try checkStatus(api, st)
        return outValues
    }

    private func extractFloatArray(_ api: UnsafePointer<OrtApi>, value: OpaquePointer) throws -> ([Float], [Int64]) {
        var infoPtr: OpaquePointer?
        try checkStatus(api, api.pointee.GetTensorTypeAndShape(value, &infoPtr))
        defer {
            if let infoPtr { api.pointee.ReleaseTensorTypeAndShapeInfo(infoPtr) }
        }
        guard let infoPtr else { return ([], []) }

        var dimCount = 0
        try checkStatus(api, api.pointee.GetDimensionsCount(infoPtr, &dimCount))
        var dims = [Int64](repeating: 0, count: dimCount)
        try dims.withUnsafeMutableBufferPointer { buf in
            try checkStatus(api, api.pointee.GetDimensions(infoPtr, buf.baseAddress, dimCount))
        }

        let elemCount = dims.reduce(1) { $0 * max(0, $1) }
        if elemCount == 0 {
            return ([], dims)
        }
        var rawPtr: UnsafeMutableRawPointer?
        try checkStatus(api, api.pointee.GetTensorMutableData(value, &rawPtr))
        guard let rawPtr else { return ([], dims) }
        let floatPtr = rawPtr.assumingMemoryBound(to: Float.self)
        let arr = Array(UnsafeBufferPointer(start: floatPtr, count: Int(elemCount)))
        return (arr, dims)
    }
}
