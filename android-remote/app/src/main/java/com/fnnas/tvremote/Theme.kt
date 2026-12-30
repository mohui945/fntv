package com.fnnas.tvremote

import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Density

/**
 * 配色取自桌面端的深蓝灰（参考图 v2-25b8718c...jpg）：
 * 平整、无阴影、1dp 细描边、大圆角，避免任何「亮蓝浮起」的 Material 默认味。
 *
 * 支持深蓝（默认）与浅色两套主题，由设置页持久化到 Prefs；
 * 顶部状态变量是 Compose 状态，切换时所有界面直接重组换色。
 */
const val THEME_BLUE = "blue"
const val THEME_LIGHT = "light"

const val TEXT_SMALL = "small"
const val TEXT_MEDIUM = "medium"
const val TEXT_LARGE = "large"

fun textScaleFor(name: String): Float = when (name) {
    TEXT_MEDIUM -> 1.15f
    TEXT_LARGE -> 1.30f
    else -> 1.0f
}

/** 在系统字体缩放基础上再乘应用内字号档位；只缩放 sp，不改 dp 布局尺寸。 */
@Composable
fun ProvideRemoteFontScale(textSize: String, content: @Composable () -> Unit) {
    val d = LocalDensity.current
    CompositionLocalProvider(
        LocalDensity provides Density(d.density, d.fontScale * textScaleFor(textSize)),
        content = content
    )
}

private data class RemotePalette(
    val bg: Color,
    val surface: Color,
    val surfaceActive: Color,
    val ink: Color,
    val inkDim: Color,
    val line: Color
)

private val BluePalette = RemotePalette(
    bg = Color(0xFF395668),
    surface = Color(0xFF445370),
    surfaceActive = Color(0xFF4E6383),
    ink = Color(0xFFE7EAEE),
    inkDim = Color(0xFFB5B9C2),
    line = Color(0xFF202B33)
)

private val LightPalette = RemotePalette(
    bg = Color(0xFFEEF3F7),
    surface = Color(0xFFFFFFFF),
    surfaceActive = Color(0xFFD7E5F0),
    ink = Color(0xFF1E2C36),
    inkDim = Color(0xFF5F6F7A),
    line = Color(0xFFC3D0DA)
)

var Bg by mutableStateOf(BluePalette.bg)
    private set
var Surface by mutableStateOf(BluePalette.surface)
    private set
var SurfaceActive by mutableStateOf(BluePalette.surfaceActive)
    private set
var Ink by mutableStateOf(BluePalette.ink)
    private set
var InkDim by mutableStateOf(BluePalette.inkDim)
    private set
var Line by mutableStateOf(BluePalette.line)
    private set

/** 录音态：两套主题统一用这个暖色，屏幕上别的都不是这个颜色，一眼能认出来 */
val Rec = Color(0xFFD9552F)

fun applyRemoteTheme(name: String) {
    val p = if (name == THEME_LIGHT) LightPalette else BluePalette
    Bg = p.bg
    Surface = p.surface
    SurfaceActive = p.surfaceActive
    Ink = p.ink
    InkDim = p.inkDim
    Line = p.line
}
