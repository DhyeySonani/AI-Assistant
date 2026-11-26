// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "JarvisAssistantIOS",
    platforms: [.iOS(.v16)],
    products: [
        .library(name: "JarvisAssistantIOS", targets: ["JarvisAssistantIOS"])
    ],
    dependencies: [
        .package(url: "https://github.com/k2-fsa/sherpa-onnx", exact: "2.0.3"),
        .package(url: "https://github.com/csukuangfj/onnxruntime-libs", exact: "1.28.2"),
    ],
    targets: [
        .target(
            name: "JarvisAssistantIOS",
            dependencies: [
                .product(name: "sherpa-onnx", package: "sherpa-onnx"),
                .product(name: "onnxruntime-macos", package: "onnxruntime-libs", condition: .when(platforms: [.macOS])),
                .product(name: "onnxruntime-ios", package: "onnxruntime-libs", condition: .when(platforms: [.iOS])),
            ],
            path: "Sources",
            resources: [
                .copy("Resources/mobile_models")
            ],
            linkerSettings: [
                .linkedLibrary("c++")
            ]
        )
    ]
)
