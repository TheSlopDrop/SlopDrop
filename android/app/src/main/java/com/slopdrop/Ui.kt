package com.slopdrop

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.View
import android.view.animation.LinearInterpolator

/** iOS-style palette, light and dark. */
class Pal(val dark: Boolean) {
    val bg = if (dark) 0xFF000000.toInt() else 0xFFF2F2F7.toInt()
    val card = if (dark) 0xFF1C1C1E.toInt() else 0xFFFFFFFF.toInt()
    val text = if (dark) 0xFFFFFFFF.toInt() else 0xFF111111.toInt()
    val sub = if (dark) 0xFF8E8E93.toInt() else 0xFF6C6C70.toInt()
    val line = if (dark) 0xFF38383A.toInt() else 0xFFE5E5EA.toInt()
    val track = if (dark) 0xFF2C2C2E.toInt() else 0xFFE5E5EA.toInt()
    val accent = 0xFF0A84FF.toInt()
    val accentSoft = if (dark) 0xFF0B2A4A.toInt() else 0xFFE3F0FF.toInt()
    val green = 0xFF30D158.toInt()
    val red = 0xFFFF453A.toInt()
}

fun round(color: Int, radius: Float) = GradientDrawable().apply {
    setColor(color)
    cornerRadius = radius
}

/** Pulsing "searching" rings around a device icon. */
class RadarView(ctx: Context, private val pal: Pal) : View(ctx) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private var t = 0f
    private val anim = ValueAnimator.ofFloat(0f, 1f).apply {
        duration = 2800
        repeatCount = ValueAnimator.INFINITE
        interpolator = LinearInterpolator()
        addUpdateListener { t = it.animatedValue as Float; invalidate() }
    }
    var active = true
        set(v) { field = v; invalidate() }
    /** false = greyed out (receiving is off), true = lit. */
    var on = true
        set(v) { field = v; invalidate() }

    override fun onAttachedToWindow() { super.onAttachedToWindow(); anim.start() }
    override fun onDetachedFromWindow() { anim.cancel(); super.onDetachedFromWindow() }

    override fun onDraw(c: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val maxR = minOf(width, height) / 2f
        val core = maxR * 0.27f
        if (active && on) {
            for (i in 0 until 3) {
                val f = (t + i / 3f) % 1f
                p.style = Paint.Style.FILL
                p.color = pal.accent
                p.alpha = ((1f - f) * 64).toInt()
                c.drawCircle(cx, cy, core + (maxR - core) * f, p)
            }
        }
        p.style = Paint.Style.FILL
        p.color = if (on) pal.accent else if (pal.dark) 0xFF3A3A3C.toInt() else 0xFFC7C7CC.toInt()
        p.alpha = 255
        c.drawCircle(cx, cy, core, p)
        // phone glyph
        val w = core * 0.62f
        val h = core * 1.05f
        p.style = Paint.Style.STROKE
        p.strokeWidth = core * 0.09f
        p.strokeCap = Paint.Cap.ROUND
        p.color = if (on || !pal.dark) Color.WHITE else 0xFF8E8E93.toInt()
        c.drawRoundRect(RectF(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), w * 0.22f, w * 0.22f, p)
        c.drawLine(cx - w * 0.16f, cy + h * 0.32f, cx + w * 0.16f, cy + h * 0.32f, p)
    }
}

/** Circular progress with a big percentage; state 1 = done tick, 2 = error. */
class RingView(ctx: Context, private val pal: Pal) : View(ctx) {
    var progress = 0f
        set(v) { field = v.coerceIn(0f, 1f); invalidate() }
    var big = ""
        set(v) { field = v; invalidate() }
    var small = ""
        set(v) { field = v; invalidate() }
    var state = 0
        set(v) { field = v; invalidate() }

    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val tp = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }

    override fun onDraw(c: Canvas) {
        val s = minOf(width, height).toFloat()
        val ox = (width - s) / 2f
        val oy = (height - s) / 2f
        val sw = s * 0.07f
        val r = RectF(ox + sw, oy + sw, ox + s - sw, oy + s - sw)
        p.style = Paint.Style.STROKE
        p.strokeWidth = sw
        p.strokeCap = Paint.Cap.ROUND
        p.strokeJoin = Paint.Join.ROUND
        p.color = pal.track
        c.drawArc(r, 0f, 360f, false, p)
        p.color = when (state) { 1 -> pal.green; 2 -> pal.red; else -> pal.accent }
        val sweep = if (state == 0) 360f * progress else 360f
        if (sweep > 0.5f) c.drawArc(r, -90f, sweep, false, p)
        val cx = ox + s / 2f
        val cy = oy + s / 2f
        when (state) {
            1 -> {
                val path = Path().apply {
                    moveTo(ox + s * 0.31f, oy + s * 0.52f)
                    lineTo(ox + s * 0.45f, oy + s * 0.65f)
                    lineTo(ox + s * 0.70f, oy + s * 0.37f)
                }
                p.strokeWidth = sw * 1.1f
                c.drawPath(path, p)
            }
            2 -> {
                tp.color = pal.red
                tp.typeface = Typeface.DEFAULT_BOLD
                tp.textSize = s * 0.34f
                c.drawText("!", cx, cy + s * 0.12f, tp)
            }
            else -> {
                tp.color = pal.text
                tp.typeface = Typeface.DEFAULT_BOLD
                tp.textSize = s * 0.2f
                c.drawText(big, cx, cy + s * 0.04f, tp)
                tp.color = pal.sub
                tp.typeface = Typeface.DEFAULT
                tp.textSize = s * 0.07f
                c.drawText(small, cx, cy + s * 0.17f, tp)
            }
        }
    }
}
