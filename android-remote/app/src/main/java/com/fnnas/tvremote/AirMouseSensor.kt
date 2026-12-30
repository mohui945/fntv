package com.fnnas.tvremote

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.sqrt

/** 纯数学部分：四元数→相对旋转向量，方便单测/复查符号。 */
object AirMouseMath {
    data class RotVec(val x: Float, val y: Float, val z: Float)

    fun conjugate(x: Float, y: Float, z: Float, w: Float): FloatArray =
        floatArrayOf(-x, -y, -z, w)

    fun multiply(a: FloatArray, b: FloatArray): FloatArray {
        val ax = a[0]; val ay = a[1]; val az = a[2]; val aw = a[3]
        val bx = b[0]; val by = b[1]; val bz = b[2]; val bw = b[3]
        return floatArrayOf(
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz
        )
    }

    fun rotVec(x0: Float, y0: Float, z0: Float, w0: Float): RotVec {
        // 四元数整体取反代表同一旋转；统一到 w>=0 避免相对旋转跨过 ±180° 翻转
        var x = x0; var y = y0; var z = z0; var w = w0
        val len = sqrt(x * x + y * y + z * z + w * w)
        if (len < 1e-6f) return RotVec(0f, 0f, 0f)
        x /= len; y /= len; z /= len; w /= len
        if (w < 0f) { x = -x; y = -y; z = -z; w = -w }
        val n = sqrt(x * x + y * y + z * z)
        if (n < 1e-6f) return RotVec(0f, 0f, 0f)
        val angle = 2f * atan2(n, w)
        val scale = angle / n
        return RotVec(x * scale, y * scale, z * scale)
    }

    /**
     * 竖持手机指向电视：绕设备 Y 轴（左右转腕）→ 光标 X；绕 X 轴（上下抬腕）→ 光标 Y。
     * 符号按 Android 设备轴（X 右、Y 上、Z 朝用户）推导，实际手感可在灵敏度里微调。
     */
    fun deltaPx(cur: RotVec, last: RotVec, pxPerRad: Float): Pair<Float, Float> {
        // +Y 相对转角：右转手腕为负，光标应向右 → dx = -vy
        // +X 相对转角：抬腕指高处为正，屏幕 Y 向下，光标应向上 → dy = -vx
        val dx = -(cur.y - last.y) * pxPerRad
        val dy = -(cur.x - last.x) * pxPerRad
        return Pair(dx, dy)
    }
}

/**
 * 飞鼠姿态传感器：以开启（或长按归零）时的姿态为零点，绝对姿态映射成光标位移。
 * 手停下来光标就停；转动手腕即可从屏幕中央移到边缘，不需要一直来回“划”。
 */
class AirMouseSensor(
    ctx: Context,
    private val onMove: (Int, Int) -> Unit,
    private val onError: (String) -> Unit = {},
    private val sensitivity: () -> Float = { 1.0f }
) : SensorEventListener {
    private val sm = ctx.applicationContext.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val sensor: Sensor? = sm.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR)
        ?: sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)

    private var zero: FloatArray? = null
    @Volatile private var resetRequested = false
    private var lastVec = AirMouseMath.RotVec(0f, 0f, 0f)
    private var smooth = AirMouseMath.RotVec(0f, 0f, 0f)
    private var accX = 0f
    private var accY = 0f
    private var registered = false

    val available: Boolean get() = sensor != null

    fun start(): Boolean {
        val s = sensor ?: run {
            onError("no_gyro")
            return false
        }
        if (registered) return true
        zero = null
        resetRequested = false
        smooth = AirMouseMath.RotVec(0f, 0f, 0f)
        lastVec = AirMouseMath.RotVec(0f, 0f, 0f)
        accX = 0f
        accY = 0f
        registered = runCatching {
            sm.registerListener(this, s, SensorManager.SENSOR_DELAY_GAME, 10_000)
        }.getOrDefault(false)
        if (!registered) onError("no_gyro")
        return registered
    }

    fun stop() {
        if (!registered) return
        runCatching { sm.unregisterListener(this) }
        registered = false
    }

    /** 长按飞鼠键：把当前手腕姿态重新记为零点，光标原地归零不跳。 */
    fun resetZero() {
        resetRequested = true
        accX = 0f
        accY = 0f
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (!registered) return
        val v = event.values
        if (v.size < 3) return
        val qx = v[0]; val qy = v[1]; val qz = v[2]
        val qw = if (v.size > 3) v[3] else 0f
        if (qw == 0f || abs(qx) + abs(qy) + abs(qz) + abs(qw) < 1e-5f) return
        val q = floatArrayOf(qx, qy, qz, qw)

        if (resetRequested || zero == null) {
            resetRequested = false
            zero = q.copyOf()
            lastVec = AirMouseMath.RotVec(0f, 0f, 0f)
            smooth = lastVec
            accX = 0f
            accY = 0f
            return
        }
        val rel = AirMouseMath.multiply(AirMouseMath.conjugate(zero!![0], zero!![1], zero!![2], zero!![3]), q)
        val raw = AirMouseMath.rotVec(rel[0], rel[1], rel[2], rel[3])
        // 一阶低通滤掉手抖；绝对角度映射，平滑不会造成累积漂移
        val a = 0.24f
        smooth = AirMouseMath.RotVec(
            smooth.x + (raw.x - smooth.x) * a,
            smooth.y + (raw.y - smooth.y) * a,
            smooth.z + (raw.z - smooth.z) * a
        )
        val pxPerRad = 3000f * sensitivity().coerceIn(0.3f, 3f)
        val (fx, fy) = AirMouseMath.deltaPx(smooth, lastVec, pxPerRad)
        lastVec = smooth
        // 保留亚像素余量，慢速细调也能走得到
        accX += fx
        accY += fy
        val ix = accX.toInt()
        val iy = accY.toInt()
        if (ix != 0 || iy != 0) {
            accX -= ix
            accY -= iy
            // 单次采样限幅，传感器异常尖峰不会把光标甩飞
            onMove(ix.coerceIn(-160, 160), iy.coerceIn(-160, 160))
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
}