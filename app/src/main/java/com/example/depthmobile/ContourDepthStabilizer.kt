package com.example.depthmobile

import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.max

/** One camera stream. The returned depth buffer is valid until the next update. */
internal class ContourDepthStabilizer {
    data class Result(val depth: FloatArray, val gate: String, val alpha: Float)

    private var filtered = FloatArray(0)
    private val previousLuma = IntArray(SAMPLE_SIZE * SAMPLE_SIZE)
    private var previousTimestampNs: Long? = null

    fun reset() {
        previousTimestampNs = null
    }

    fun update(depth: FloatArray, luma: IntArray, timestampNs: Long): Result {
        val previousTimestamp = previousTimestampNs
        val elapsedNs = if (previousTimestamp == null) 0L else timestampNs - previousTimestamp
        val gate = when {
            previousTimestamp == null || filtered.size != depth.size -> "initial"
            elapsedNs <= 0L || elapsedNs > MAX_GAP_NS -> "timestamp_gap"
            else -> motionGate(luma)
        }
        luma.copyInto(previousLuma)
        previousTimestampNs = timestampNs
        if (gate != "stable") {
            if (filtered.size != depth.size) filtered = FloatArray(depth.size)
            depth.copyInto(filtered)
            return Result(filtered, gate, 1f)
        }
        val alpha = (1 - exp(-elapsedNs / TIME_CONSTANT_NS)).toFloat()
        for (index in depth.indices) {
            val sample = depth[index]
            val old = filtered[index]
            // Use the current observation at invalid pixels and large depth jumps.
            filtered[index] = if (sample.isFinite() && sample > 0f && old.isFinite() && old > 0f &&
                abs(sample - old) <= max(0.35f, 0.15f * sample)
            ) old + alpha * (sample - old) else sample
        }
        return Result(filtered, gate, alpha)
    }

    private fun motionGate(luma: IntArray): String {
        var texture = 0L
        var difference = 0L
        for (y in 1 until SAMPLE_SIZE - 1) {
            for (x in 1 until SAMPLE_SIZE - 1) {
                val i = y * SAMPLE_SIZE + x
                texture += abs(previousLuma[i + 1] - previousLuma[i - 1]) +
                    abs(previousLuma[i + SAMPLE_SIZE] - previousLuma[i - SAMPLE_SIZE])
                difference += abs(luma[i] - previousLuma[i])
            }
        }
        val samples = (SAMPLE_SIZE - 2) * (SAMPLE_SIZE - 2)
        if (texture < 8L * samples) return "low_texture"
        // Texture-normalized appearance change is a conservative gate, not image registration.
        return if (difference > 8L * samples || 5 * difference > texture) "image_change" else "stable"
    }

    companion object {
        const val SAMPLE_SIZE = 64
        private const val MAX_GAP_NS = 500_000_000L
        private const val TIME_CONSTANT_NS = 1_600_000_000.0
    }
}
