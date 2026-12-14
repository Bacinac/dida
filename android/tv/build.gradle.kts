import java.util.Properties

plugins {
    id("com.android.application")
}

val verCode: Int = ((project.findProperty("versionCode") as String?) ?: "1").toInt()
val verName: String = (project.findProperty("versionName") as String?) ?: "v0.0.0-dev"

android {
    namespace = "biz.boskovic.dida.tv"
    compileSdk {
        version = release(37) { minorApiLevel = 2 }
    }
    buildToolsVersion = "37.0.0"

    defaultConfig {
        applicationId = "biz.boskovic.dida.tv"
        minSdk = 26
        targetSdk = 36
        versionCode = verCode
        versionName = verName
    }

    lint {
        // targetSdk stays below 37: API 37 makes local-network access a runtime
        // permission, and a notification's picture is fetched from the house's LAN.
        disable += "OldTargetApi"
    }

    signingConfigs {
        create("release") {
            val props = rootProject.file("keystore/keystore.properties")
            if (props.exists()) {
                val p = Properties().apply { props.inputStream().use { load(it) } }
                storeFile = rootProject.file(p.getProperty("storeFile"))
                storePassword = p.getProperty("storePassword")
                keyAlias = p.getProperty("keyAlias")
                keyPassword = p.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
