package com.fnnas.tvremote

import androidx.compose.ui.graphics.Color

/**
 * 配色取自桌面端的深蓝灰（参考图 v2-25b8718c...jpg）：
 * 平整、无阴影、1dp 细描边、大圆角，避免任何「亮蓝浮起」的 Material 默认味。
 */
val Bg = Color(0xFF395668)
val Surface = Color(0xFF445370)
val SurfaceActive = Color(0xFF4E6383)
val Ink = Color(0xFFE7EAEE)
val InkDim = Color(0xFFB5B9C2)
val Line = Color(0xFF202B33)
/** 录音态：唯一一处暖色，屏幕上别的都不是这个颜色，一眼能认出来 */
val Rec = Color(0xFFD9552F)
