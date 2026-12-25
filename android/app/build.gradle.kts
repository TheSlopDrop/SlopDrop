import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Signing details live in a file that is NOT part of the project, so they never travel with the source:
//   ~/.slopdrop/keystore.properties   (older: ~/.wifishare/..., still read; or keystore.properties next to settings.gradle.kts)
val signingProps = Properties().apply {
    listOf(File(System.getProperty("user.home"), ".slopdrop/keystore.properties"),
           File(System.getProperty("user.home"), ".wifishare/keystore.properties"),
           File(rootDir, "keystore.properties"))
        .firstOrNull { it.exists() }?.inputStream()?.use { load(it) }
}

android {
    namespace = "com.slopdrop"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.slopdrop"
        minSdk = 29
        targetSdk = 34
        // Updating in place needs two things: the SAME signing key (below) and a HIGHER versionCode than the installed app.
        // The code is the build time in minutes, so every new build is automatically "newer" and installs over the old one.
        versionCode = (System.currentTimeMillis() / 60000L).toInt()
        versionName = "17.6"
    }
    signingConfigs {
        // YOUR OWN signing key, kept outside the project (see README: "Your own signing key"). Without it the app is
        // signed with Android Studio's debug key, which differs from computer to computer, so updates won't install.
        if (signingProps.isNotEmpty()) {
            create("slopdrop") {
                storeFile = File(signingProps.getProperty("storeFile"))
                storePassword = signingProps.getProperty("storePassword")
                keyAlias = signingProps.getProperty("keyAlias")
                keyPassword = signingProps.getProperty("keyPassword")
            }
        }
    }
    buildTypes {
        debug { signingConfig = signingConfigs.findByName("slopdrop") ?: signingConfigs.getByName("debug") }
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("slopdrop")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    lint { abortOnError = false }
}
// No third-party dependencies on purpose: fewer things that can break the build.
