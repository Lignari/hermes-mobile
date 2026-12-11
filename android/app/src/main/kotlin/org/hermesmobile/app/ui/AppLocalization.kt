package org.hermesmobile.app.ui

import android.app.LocaleManager
import android.content.Context
import android.content.res.Configuration
import android.os.Build
import android.os.LocaleList
import androidx.annotation.PluralsRes
import androidx.annotation.StringRes
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.platform.LocalContext
import java.util.Locale

/**
 * 5 supported interface languages in the strict left-to-right flag order of UI_DESIGN_SYSTEM §7.1
 * (UK first, never US; Polish second). English (UK) is the default.
 */
enum class AppLanguage(val tag: String, val localeTag: String, val nativeName: String) {
    EN_UK("en", "en-GB", "English (UK)"),
    PL("pl", "pl-PL", "Polski"),
    DE("de", "de-DE", "Deutsch"),
    ES("es", "es-ES", "Español"),
    FR("fr", "fr-FR", "Français");

    companion object {
        fun fromTag(value: String?): AppLanguage = entries.firstOrNull { it.tag == value } ?: EN_UK
    }
}

/** Builds a Context whose resources resolve in [language], independently of the device locale. */
fun localizedContext(base: Context, language: AppLanguage): Context {
    val config = Configuration(base.resources.configuration)
    config.setLocale(Locale.forLanguageTag(language.localeTag))
    return base.createConfigurationContext(config)
}

/** Only an explicit per-app choice overrides the saved in-app language (English UK on first launch). */
internal fun systemAppLanguage(context: Context): AppLanguage? {
    if (Build.VERSION.SDK_INT < 33) return null
    return runCatching {
        val locales = context.getSystemService(LocaleManager::class.java)?.applicationLocales
        if (locales == null || locales.isEmpty) null
        else AppLanguage.entries.firstOrNull { it.tag == locales[0].language }
    }.getOrNull()
}

/** Mirrors the in-app choice into Android's per-app language setting (API 33+); never throws. */
fun applySystemAppLanguage(context: Context, language: AppLanguage) {
    if (Build.VERSION.SDK_INT >= 33) {
        runCatching {
            context.getSystemService(LocaleManager::class.java)
                ?.applicationLocales = LocaleList.forLanguageTags(language.localeTag)
        }
    }
}

val LocalAppLanguage = staticCompositionLocalOf { AppLanguage.EN_UK }
val LocalLocalizedContext = staticCompositionLocalOf<Context?> { null }

/** Process-wide mirror of the chosen language for non-Compose code paths (error formatter, diagnostics). */
object AppLanguageRegistry {
    @Volatile
    var current: AppLanguage = AppLanguage.EN_UK
}

/** Pure-JVM 5-language resolver using [language] (defaulting to [AppLanguageRegistry.current]) for non-Context/JVM-tested code paths. */
fun localizedText(
    pl: String,
    en: String,
    de: String,
    es: String,
    fr: String,
    language: AppLanguage = AppLanguageRegistry.current,
): String = when (language) {
    AppLanguage.PL -> pl
    AppLanguage.EN_UK -> en
    AppLanguage.DE -> de
    AppLanguage.ES -> es
    AppLanguage.FR -> fr
}

@Composable
fun ProvideAppLanguage(language: AppLanguage, content: @Composable () -> Unit) {
    val base = LocalContext.current
    DisposableEffect(language) {
        val prev = AppLanguageRegistry.current
        AppLanguageRegistry.current = language
        onDispose {
            // R15-32: Preserve persisted user language for background services on Activity destroy;
            // only restore previous value when nested/test scopes unmount.
            val persisted = runCatching { UiPreferences(base).appLanguage }.getOrNull()
            AppLanguageRegistry.current = persisted ?: prev
        }
    }
    val localized = remember(base, language) { localizedContext(base, language) }
    CompositionLocalProvider(
        LocalAppLanguage provides language,
        LocalLocalizedContext provides localized,
        content = content,
    )
}

@Composable
private fun activeLocalizedContext(): Context {
    val base = LocalContext.current
    // Without a provider, stay deterministic in English (UK) (the app default) rather than the device locale.
    return LocalLocalizedContext.current ?: remember(base) { localizedContext(base, AppLanguage.EN_UK) }
}

@Composable
fun tr(@StringRes id: Int, vararg args: Any): String {
    val ctx = activeLocalizedContext()
    return if (args.isEmpty()) ctx.getString(id) else ctx.getString(id, *args)
}

@Composable
fun trPlural(@PluralsRes id: Int, count: Int, vararg args: Any): String {
    val ctx = activeLocalizedContext()
    val formatArgs = if (args.isEmpty()) arrayOf<Any>(count) else args.toList().toTypedArray()
    return ctx.resources.getQuantityString(id, count, *formatArgs)
}
