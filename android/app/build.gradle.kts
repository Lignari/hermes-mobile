import java.util.Properties

plugins { id("com.android.application"); id("org.jetbrains.kotlin.android"); id("org.jetbrains.kotlin.plugin.compose") }
val signingProps = Properties().apply {
 val f = rootProject.file("signing.properties")
 if (f.isFile) f.inputStream().use { load(it) }
}
fun cfgValue(key: String): String? =
 providers.environmentVariable(key).orNull?.takeIf { it.isNotBlank() }
  ?: signingProps.getProperty(key)?.takeIf { it.isNotBlank() }

val resolvedAppId = cfgValue("HERMES_APP_ID") ?: "org.hermesmobile.app"

android {
 val releaseStorePath = cfgValue("HERMES_RELEASE_STORE_FILE")
 val hasReleaseSigning = !releaseStorePath.isNullOrBlank() && file(releaseStorePath).isFile
 if (hasReleaseSigning) {
  signingConfigs.create("release") {
   storeFile = file(releaseStorePath!!)
   storePassword = cfgValue("HERMES_RELEASE_STORE_PASSWORD") ?: ""
   keyAlias = cfgValue("HERMES_RELEASE_KEY_ALIAS") ?: ""
   keyPassword = cfgValue("HERMES_RELEASE_KEY_PASSWORD") ?: ""
  }
 }
 namespace = "org.hermesmobile.app"
 compileSdk = 36
 defaultConfig {
  applicationId = resolvedAppId
  minSdk = 31
  targetSdk = 36
  versionCode = 101
  versionName = "1.0.0"
  manifestPlaceholders["appLabel"] = "Hermes"
 }
 buildTypes {
  getByName("debug") {
   applicationIdSuffix = ".preview"
   manifestPlaceholders["appLabel"] = "Hermes"
   // Keep the installed identity/signing key, but do not ship a debuggable app.
   isDebuggable = false
   isMinifyEnabled = true
   isShrinkResources = true
   proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
  }
  getByName("release") {
   isDebuggable = false
   isMinifyEnabled = true
   isShrinkResources = true
   proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
   if (hasReleaseSigning) {
    signingConfig = signingConfigs.getByName("release")
   }
   manifestPlaceholders["appLabel"] = "Hermes"
  }
 }
 buildFeatures { compose = true }
 compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }

 testOptions {
  unitTests.isReturnDefaultValues = true
  unitTests.isIncludeAndroidResources = true
  unitTests.all {
   it.systemProperty("robolectric.dependency.repo.url", "https://repo.maven.apache.org/maven2")
   val roboCache = cfgValue("HERMES_ROBOLECTRIC_CACHE")
   if (roboCache != null) {
    it.systemProperty("maven.repo.local", roboCache)
   }
  }
 }
}
kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }
dependencies {
 implementation("androidx.core:core-ktx:1.16.0")
 implementation("androidx.core:core-splashscreen:1.0.1")
 implementation("androidx.fragment:fragment:1.8.9")
 implementation(platform("androidx.compose:compose-bom:2025.08.01"))
 implementation("androidx.activity:activity-compose:1.10.1")
 implementation("androidx.compose.material3:material3")
 implementation("androidx.compose.material:material-icons-extended")
 implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.2")
 implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
 implementation("com.squareup.okhttp3:okhttp:4.12.0")
 testImplementation(platform("androidx.compose:compose-bom:2025.08.01"))
 testImplementation("androidx.compose.ui:ui-test-junit4")
 testImplementation("junit:junit:4.13.2")
 testImplementation("org.robolectric:robolectric:4.17")
 testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
 testImplementation("com.squareup.okhttp3:okhttp-tls:4.12.0")
 testImplementation("org.json:json:20250517")
}
