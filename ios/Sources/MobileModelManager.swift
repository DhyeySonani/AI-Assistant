import Foundation

public enum MobileModelPaths {
    public static func modelsRootURL() -> URL? {
        #if SWIFT_PACKAGE
        if let modURL = Bundle.module.url(forResource: "mobile_models", withExtension: nil) {
            return modURL
        }
        #endif
        if let mainURL = Bundle.main.url(forResource: "mobile_models", withExtension: nil) {
            return mainURL
        }
        if let resPath = Bundle.main.resourceURL?.appendingPathComponent("mobile_models"),
           FileManager.default.fileExists(atPath: resPath.path) {
            return resPath
        }
        return nil
    }

    public static func fileURL(_ relativePath: String) -> URL? {
        guard let root = modelsRootURL() else { return nil }
        let url = root.appendingPathComponent(relativePath)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    public static func hasSpeechModels() -> Bool {
        fileURL("silero_vad.int8.onnx") != nil &&
        fileURL("whisper-medium/encoder.int8.onnx") != nil &&
        fileURL("whisper-medium/decoder.int8.onnx") != nil &&
        fileURL("whisper-medium/tokens.txt") != nil
    }

    public static func hasPiperModels() -> Bool {
        fileURL("piper-en/model.onnx") != nil &&
        fileURL("piper-en/tokens.txt") != nil &&
        fileURL("piper-en/lexicon.txt") != nil
    }

    public static func hasNllbModels() -> Bool {
        fileURL("nllb/encoder_model_quantized.onnx") != nil &&
        fileURL("nllb/decoder_model_merged_quantized.onnx") != nil &&
        fileURL("nllb/nllb_vocab.txt") != nil &&
        fileURL("nllb/nllb_merges.txt") != nil
    }
}
