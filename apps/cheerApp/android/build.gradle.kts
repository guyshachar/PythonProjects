// Plugin versions live here and are applied without a version in app/build.gradle.kts.
// Same toolchain as this repo's other Android apps (classX/, cuckoo/): AGP 9.x has built-in
// Kotlin, so there's no org.jetbrains.kotlin.android plugin.
plugins {
    id("com.android.application") version "9.3.1" apply false
    id("org.jetbrains.kotlin.plugin.serialization") version "2.2.10" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.2.10" apply false
}
