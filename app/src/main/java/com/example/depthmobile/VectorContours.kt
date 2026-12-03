package com.example.depthmobile

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.hypot
import kotlin.math.max

internal data class VectorCurve(
    val meters: Float,
    val confidence: Float,
    // Start, followed by cubic Bézier control/control/end triples (x, y).
    val points: FloatArray,
    val id: Int = 0,
    val smoothed: Boolean = false
) {
    val pieces get() = (points.size - 2) / 6

    fun reversed(): FloatArray = FloatArray(points.size).also { result ->
        for (index in points.indices step 2) {
            val source = points.size - index - 2
            result[index] = points[source]
            result[index + 1] = points[source + 1]
        }
    }

    fun closed(): Boolean = distance(points, 0, points, points.size - 2) < 0.1f

    fun middle(axis: Int): Float {
        val knot = (pieces / 2) * 6 + axis
        if (pieces % 2 == 0) return points[knot]
        return (points[knot] + 3 * points[knot + 2] + 3 * points[knot + 4] + points[knot + 6]) / 8f
    }
}

internal data class VectorContours(val width: Int, val height: Int, val curves: List<VectorCurve>) {
    companion object {
        fun decode(data: FloatArray, modelWidth: Int, modelHeight: Int): VectorContours? {
            if (data.size < 2 || !data[0].isFinite() || !data[1].isFinite()) return null
            val width = data[0].toInt()
            val height = data[1].toInt()
            if (width !in 1..modelWidth || height !in 1..modelHeight ||
                width.toFloat() != data[0] || height.toFloat() != data[1]
            ) return null
            val curves = mutableListOf<VectorCurve>()
            var index = 2
            while (data.size - index >= 5) {
                val meters = data[index++]
                val confidence = data[index++]
                val count = data[index++]
                val pieces = count.toInt()
                if (!count.isFinite() || count != pieces.toFloat() ||
                    pieces !in 0..((data.size - index - 2) / 6)
                ) break
                val end = index + 2 + 6 * pieces
                if (pieces > 0 && meters.isFinite() && meters > 0f && confidence in 0f..1f) {
                    val points = data.copyOfRange(index, end)
                    if ((points.indices step 2).all {
                            points[it] in -width.toFloat()..2f * width && points[it + 1] in -height.toFloat()..2f * height
                        }
                    ) curves.add(VectorCurve(meters, confidence, points))
                }
                index = end
            }
            return VectorContours(width, height, curves)
        }
    }
}

internal fun distance(a: FloatArray, i: Int, b: FloatArray, j: Int): Float =
    hypot(a[i] - b[j], a[i + 1] - b[j + 1])

/** Tracks same-depth curves. Unsupported smoothing falls back to the current observation. */
internal class CurveTracker {
    private data class Match(val index: Int, val cost: Float, val reverse: Boolean)

    private var previous = emptyList<VectorCurve>()
    private var lastSize: Pair<Int, Int>? = null
    private var lastTimestampNs = 0L
    private var nextId = 1

    fun reset() {
        previous = emptyList()
        lastSize = null
        lastTimestampNs = 0L
    }

    fun update(current: VectorContours, depth: FloatArray, stride: Int, timestampNs: Long): VectorContours {
        val size = current.width to current.height
        if (lastSize != size || timestampNs <= lastTimestampNs || timestampNs - lastTimestampNs > MAX_GAP_NS) reset()
        lastSize = size
        lastTimestampNs = timestampNs
        val currentMatches = arrayOfNulls<Match>(current.curves.size)
        val previousMatches = arrayOfNulls<Match>(previous.size)
        for ((i, curve) in current.curves.withIndex()) {
            for ((j, prior) in previous.withIndex()) {
                if (curve.meters != prior.meters || curve.closed() != prior.closed()) continue
                val a = curve.points
                val b = prior.points
                val forward = max(distance(a, 0, b, 0), distance(a, a.size - 2, b, b.size - 2))
                val backward = max(distance(a, 0, b, b.size - 2), distance(a, a.size - 2, b, 0))
                val reverse = backward < forward
                val endpointError = minOf(forward, backward)
                if (endpointError > MAX_MATCH_PX) continue
                val midpointError = hypot(curve.middle(0) - prior.middle(0), curve.middle(1) - prior.middle(1))
                if (midpointError > MAX_MATCH_PX) continue
                val cost = endpointError + midpointError
                if (currentMatches[i]?.let { cost < it.cost } != false) currentMatches[i] = Match(j, cost, reverse)
                if (previousMatches[j]?.let { cost < it.cost } != false) previousMatches[j] = Match(i, cost, reverse)
            }
        }
        val updated = current.curves.mapIndexed { index, curve ->
            val match = currentMatches[index]
            if (match == null || previousMatches[match.index]?.index != index) {
                curve.copy(id = nextId++)
            } else {
                val prior = previous[match.index]
                val aligned = if (match.reverse) curve.reversed() else curve.points
                val blended = blend(aligned, prior.points)
                if (blended != null && supports(blended, curve.meters, current, depth, stride)) {
                    curve.copy(points = blended, id = prior.id, smoothed = true)
                } else {
                    curve.copy(points = aligned, id = prior.id)
                }
            }
        }
        previous = updated
        return current.copy(curves = updated)
    }

    private fun blend(current: FloatArray, prior: FloatArray): FloatArray? {
        if (current.size != prior.size) return null
        if ((current.indices step 2).any { distance(current, it, prior, it) > MAX_BLEND_PX }) return null
        return FloatArray(current.size) { current[it] + (prior[it] - current[it]) * 0.35f }
    }

    private fun supports(points: FloatArray, meters: Float, frame: VectorContours, depth: FloatArray, stride: Int): Boolean {
        val offsetX = (stride - frame.width) / 2
        val offsetY = (depth.size / stride - frame.height) / 2
        for (i in 0 until points.size - 2 step 6) {
            val bound = distance(points, i, points, i + 2) + distance(points, i + 2, points, i + 4) +
                distance(points, i + 4, points, i + 6)
            val steps = ceil(bound).toInt().coerceAtLeast(1)
            for (step in 0..steps) {
                val t = step.toFloat() / steps
                val u = 1f - t
                fun coordinate(axis: Int): Float = u * u * u * points[i + axis] +
                    3 * u * u * t * points[i + 2 + axis] + 3 * u * t * t * points[i + 4 + axis] +
                    t * t * t * points[i + 6 + axis]
                val x = coordinate(0)
                val y = coordinate(1)
                if (x < 0f || x >= frame.width || y < 0f || y >= frame.height) return false
                val observation = depth[(y.toInt() + offsetY) * stride + x.toInt() + offsetX]
                if (!observation.isFinite() || abs(observation - meters) > 0.04f + 0.04f * meters) return false
            }
        }
        return true
    }

    private companion object {
        const val MAX_GAP_NS = 500_000_000L
        const val MAX_MATCH_PX = 10f
        const val MAX_BLEND_PX = 4f
    }
}
