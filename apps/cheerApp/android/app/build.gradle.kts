plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

android {
    namespace = "com.refereex.cheerapp"
    compileSdk = 37

    defaultConfig {
        // Own app id: CheerApp is a standalone product, not a feature of another app here.
        applicationId = "com.refereex.cheerapp"
        minSdk = 26
        targetSdk = 37
        versionCode = 1
        versionName = "0.1.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    // One API base per flavor. There's no deployed CheerApp backend yet, so both currently point
    // at a local dev server: 10.0.2.2 is the emulator's alias for the host machine. The join
    // screen also lets you override the server URL at runtime (e.g. your Mac's LAN IP for a
    // physical phone), saved in SharedPreferences.
    flavorDimensions += "env"
    productFlavors {
        create("dev") {
            dimension = "env"
            applicationIdSuffix = ".dev"
            buildConfigField("String", "API_BASE_URL", "\"http://10.0.2.2:5100\"")
        }
        create("prod") {
            dimension = "env"
            // TODO: real URL once the backend is deployed (docs/ROADMAP.md Phase 1).
            buildConfigField("String", "API_BASE_URL", "\"https://api-cheerapp.refereex.com\"")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // No release keystore provisioned yet: sign with the debug key so release builds
            // stay installable for internal testing (same fallback as classX/android).
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    packaging {
        resources.excludes.add("/META-INF/{AL2.0,LGPL2.1}")
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.06.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.11.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.0")
    debugImplementation("androidx.compose.ui:ui-tooling")

    // Per-app language (EN/עב switcher) needs an AppCompatActivity.
    implementation("androidx.appcompat:appcompat:1.7.1")

    implementation("com.squareup.okhttp3:okhttp:5.4.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.11.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")

    // Video/audio cues: ExoPlayer instances prepared before showtime (assets/AssetStore.kt).
    implementation("androidx.media3:media3-exoplayer:1.8.0")
    implementation("androidx.media3:media3-ui:1.8.0")

    // Fan location: fused GPS (LocationReporter.kt). BLE beacon scanning uses the platform
    // BluetoothLeScanner directly - no beacon library needed for iBeacon parsing.
    implementation("com.google.android.gms:play-services-location:21.3.0")

    // Zone QR check-in: Google's code scanner UI, so no CAMERA permission or camera code here.
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-play-services:1.10.2")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
}
