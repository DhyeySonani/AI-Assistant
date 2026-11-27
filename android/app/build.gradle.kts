plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.jarvis.assistant"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.jarvis.assistant"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0.0"

        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    androidResources {
        noCompress += listOf("onnx", "txt", "json", "bin")
    }

    packaging {
        jniLibs {
            excludes += listOf("lib/x86/**", "lib/armeabi-v7a/**")
            pickFirsts += listOf("**/libc++_shared.so", "**/libonnxruntime.so")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        pip {
            install("numpy")
            install("requests")
            install("pillow")
            install("qrcode")
            install("langdetect")
        }
    }
    sourceSets {
        getByName("main") {
            srcDirs("src/main/python", "../../src")
        }
    }
}

dependencies {
    implementation(files("libs/sherpa-onnx-static-link-onnxruntime.aar"))
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.20.0")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
}
