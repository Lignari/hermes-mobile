package org.hermesmobile.app.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** Monochrome-first palette (UI_DESIGN_SYSTEM §1.1). No dynamic Material You tint enters the chrome. */
fun hermesColorScheme(light: Boolean): ColorScheme {
    val text = if (light) Color(0xff141414) else Color(0xfff5f5f5)
    val muted = if (light) Color(0xff686868) else Color(0xffaaaaaa)
    val page = if (light) Color.White else Color(0xff121212)
    val surface = if (light) Color.White else Color(0xff111111)
    val card = if (light) Color(0xffeeeeee) else Color(0xff272727)
    val cardLow = if (light) Color(0xfff5f5f5) else Color(0xff1e1e1e)
    val border = if (light) Color(0xffd1d1d1) else Color(0xff3c3c3c)
    val user = if (light) Color(0xffe0e0e0) else Color(0xff303030)
    val base = if (light) lightColorScheme() else darkColorScheme()
    return base.copy(
        primary = text, onPrimary = page, primaryContainer = card, onPrimaryContainer = text,
        inversePrimary = page,
        secondary = text, onSecondary = page, secondaryContainer = user, onSecondaryContainer = text,
        tertiary = text, onTertiary = page, tertiaryContainer = card, onTertiaryContainer = text,
        background = page, onBackground = text, surface = surface, onSurface = text,
        surfaceVariant = card, onSurfaceVariant = muted, surfaceTint = Color.Transparent,
        inverseSurface = text, inverseOnSurface = page,
        outline = border, outlineVariant = border, scrim = Color.Black,
        surfaceBright = card, surfaceDim = page,
        surfaceContainerLowest = page, surfaceContainerLow = cardLow, surfaceContainer = card,
        surfaceContainerHigh = card, surfaceContainerHighest = card,
        error = if (light) Color(0xffb61d2f) else Color(0xffff3046), onError = Color.White,
    )
}

/** Native mobile Material 3 scale (UI_DESIGN_SYSTEM §5.1, FR-051): body 15 sp, list 15 sp, label >= 11 sp. */
fun hermesTypography(): Typography {
    val body = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontSize = 15.sp,
        lineHeight = 22.sp,
        fontWeight = FontWeight.Normal,
        letterSpacing = 0.sp,
    )
    return Typography(
        displayLarge = body.copy(fontSize = 28.sp, lineHeight = 34.sp, fontWeight = FontWeight.SemiBold),
        displayMedium = body.copy(fontSize = 26.sp, lineHeight = 32.sp, fontWeight = FontWeight.SemiBold),
        displaySmall = body.copy(fontSize = 24.sp, lineHeight = 30.sp, fontWeight = FontWeight.SemiBold),
        headlineLarge = body.copy(fontSize = 24.sp, lineHeight = 30.sp, fontWeight = FontWeight.SemiBold),
        headlineMedium = body.copy(fontSize = 22.sp, lineHeight = 28.sp, fontWeight = FontWeight.SemiBold),
        headlineSmall = body.copy(fontSize = 22.sp, lineHeight = 28.sp, fontWeight = FontWeight.SemiBold, letterSpacing = (-0.4).sp),
        titleLarge = body.copy(fontSize = 21.sp, lineHeight = 27.sp, fontWeight = FontWeight.SemiBold, letterSpacing = (-0.3).sp),
        titleMedium = body.copy(fontSize = 15.sp, lineHeight = 20.sp, fontWeight = FontWeight.Medium, letterSpacing = (-0.1).sp),
        titleSmall = body.copy(fontSize = 14.sp, lineHeight = 19.sp, fontWeight = FontWeight.Medium),
        bodyLarge = body,
        bodyMedium = body,
        bodySmall = body.copy(fontSize = 13.sp, lineHeight = 18.sp),
        labelLarge = body.copy(fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.Medium),
        labelMedium = body.copy(fontSize = 12.sp, lineHeight = 16.sp, fontWeight = FontWeight.Medium),
        labelSmall = body.copy(fontSize = 11.sp, lineHeight = 15.sp, fontWeight = FontWeight.Normal),
    )
}

fun hermesShapes(): Shapes = Shapes(
    extraSmall = RoundedCornerShape(7.dp),
    small = RoundedCornerShape(11.dp),
    medium = RoundedCornerShape(15.dp),
    large = RoundedCornerShape(18.dp),
    extraLarge = RoundedCornerShape(24.dp),
)
