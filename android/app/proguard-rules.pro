# Cache and voice policy store explicit enum names across app updates.
# Keep this tiny wire surface while shrinking unused Compose icons/libraries.
-keep enum org.hermesmobile.app.voice.** { *; }

# Strip verbose/debug/info logcat calls from all minified builds (OWASP MASVS-STORAGE-2).
-assumenosideeffects class android.util.Log {
    public static *** v(...);
    public static *** d(...);
    public static *** i(...);
}
