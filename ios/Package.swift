// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "JarvisAssistantIOS",
    platforms: [.iOS(.v16)],
    products: [
        .library(name: "JarvisAssistantIOS", targets: ["JarvisAssistantIOS"])
    ],
    targets: [
        .target(name: "JarvisAssistantIOS", path: "Sources")
    ]
)
