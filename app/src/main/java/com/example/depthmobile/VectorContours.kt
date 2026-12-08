package com.example.depthmobile

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.sqrt

internal data class VectorCurve(
    val meters: Float,
    val confidence: Float,
    // Start, followed by cubic Bézier control/control/end triples (x, y).
    val points: FloatArray,
    val id: Int = 0,
    val smoothed: Boolean = false,
    val trackingOutcome: String? = null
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
    private data class Shape(val samples: FloatArray, val length: Float, val x: Float, val y: Float)

    private var previous = emptyList<VectorCurve>()
    private var previousShapes = emptyList<Shape>()
    private var lastSize: Pair<Int, Int>? = null
    private var lastTimestampNs = 0L
    private var nextId = 1

    fun reset() {
        previous = emptyList()
        previousShapes = emptyList()
        lastSize = null
        lastTimestampNs = 0L
    }

    fun update(current: VectorContours, depth: FloatArray, stride: Int, timestampNs: Long): VectorContours {
        val size = current.width to current.height
        val resetForDiscontinuity = lastSize != size || timestampNs <= lastTimestampNs ||
            timestampNs - lastTimestampNs > MAX_GAP_NS
        if (resetForDiscontinuity) reset()
        lastSize = size
        lastTimestampNs = timestampNs
        val currentMatches = arrayOfNulls<Match>(current.curves.size)
        val previousMatches = arrayOfNulls<Match>(previous.size)
        val shapes = current.curves.map(::shape)
        val stages = IntArray(current.curves.size)
        for ((i, curve) in current.curves.withIndex()) {
            val a = shapes[i]
            for ((j, prior) in previous.withIndex()) {
                if (curve.meters != prior.meters) continue
                stages[i] = max(stages[i], 1)
                if (curve.closed() != prior.closed()) continue
                stages[i] = max(stages[i], 2)
                val b = previousShapes[j]
                if (minOf(a.length, b.length) < 0.5f * max(a.length, b.length)) continue
                stages[i] = max(stages[i], 3)
                val dx = a.x - b.x
                val dy = a.y - b.y
                val shift = hypot(dx, dy)
                if (shift > MAX_CENTROID_SHIFT_PX) continue
                stages[i] = max(stages[i], 4)
                val forward = shapeError(a, b, dx, dy, false)
                val backward = shapeError(a, b, dx, dy, true)
                val reverse = backward < forward
                val error = minOf(forward, backward)
                if (error > MAX_SHAPE_ERROR_PX || error > max(2f, 0.2f * minOf(a.length, b.length))) continue
                stages[i] = 5
                val cost = error + 0.35f * shift
                if (currentMatches[i]?.let { cost < it.cost } != false) currentMatches[i] = Match(j, cost, reverse)
                if (previousMatches[j]?.let { cost < it.cost } != false) previousMatches[j] = Match(i, cost, reverse)
            }
        }
        val updated = current.curves.mapIndexed { index, curve ->
            val match = currentMatches[index]
            if (match == null || previousMatches[match.index]?.index != index) {
                val outcome = if (resetForDiscontinuity) "reset" else when (stages[index]) {
                    0 -> "no_same_depth"
                    1 -> "open_closed_mismatch"
                    2 -> "length_gate"
                    3 -> "centroid_gate"
                    4 -> "shape_gate"
                    else -> "no_reciprocal_match"
                }
                curve.copy(id = nextId++, trackingOutcome = outcome)
            } else {
                val prior = previous[match.index]
                val aligned = if (match.reverse) curve.reversed() else curve.points
                val blended = blend(aligned, prior.points)
                if (blended != null && supports(blended, curve.meters, current, depth, stride)) {
                    curve.copy(points = blended, id = prior.id, smoothed = true, trackingOutcome = "smoothed")
                } else {
                    val reason = when {
                        aligned.size != prior.points.size -> "control_count"
                        blended == null -> "no_blend_motion"
                        else -> "depth_support"
                    }
                    curve.copy(points = aligned, id = prior.id, trackingOutcome = reason)
                }
            }
        }
        previous = updated
        previousShapes = updated.mapIndexed { index, curve ->
            if (curve.points === current.curves[index].points) shapes[index] else shape(curve)
        }
        return current.copy(curves = updated)
    }

    private fun blend(current: FloatArray, prior: FloatArray): FloatArray? {
        if (current.size != prior.size) return null
        val displacement = (current.indices step 2).maxOf { distance(current, it, prior, it) }
        if (displacement == 0f) return null
        val weight = minOf(0.35f, MAX_BLEND_PX / displacement)
        return FloatArray(current.size) { current[it] + (prior[it] - current[it]) * weight }
    }

    private fun shape(curve: VectorCurve): Shape {
        val points = curve.points
        val steps = curve.pieces * 8
        val vertices = FloatArray((steps + 1) * 2)
        val lengths = FloatArray(steps + 1)
        vertices[0] = points[0]
        vertices[1] = points[1]
        for (step in 0 until steps) {
            val offset = step / 8 * 6
            val t = (step % 8 + 1) / 8f
            val output = (step + 1) * 2
            vertices[output] = coordinate(points, offset, t)
            vertices[output + 1] = coordinate(points, offset + 1, t)
            lengths[step + 1] = lengths[step] + distance(vertices, output - 2, vertices, output)
        }
        val total = lengths.last()
        val samples = FloatArray(SHAPE_SAMPLES * 2)
        var segment = 1
        var x = 0f
        var y = 0f
        for (sample in 0 until SHAPE_SAMPLES) {
            val target = total * sample / (SHAPE_SAMPLES - 1)
            while (segment < steps && lengths[segment] < target) segment++
            val length = lengths[segment] - lengths[segment - 1]
            val fraction = if (length > 0) (target - lengths[segment - 1]) / length else 0f
            val start = (segment - 1) * 2
            samples[sample * 2] = vertices[start] + fraction * (vertices[start + 2] - vertices[start])
            samples[sample * 2 + 1] = vertices[start + 1] + fraction * (vertices[start + 3] - vertices[start + 1])
            x += samples[sample * 2]
            y += samples[sample * 2 + 1]
        }
        return Shape(samples, total, x / SHAPE_SAMPLES, y / SHAPE_SAMPLES)
    }

    private fun shapeError(a: Shape, b: Shape, dx: Float, dy: Float, reverse: Boolean): Float {
        var squared = 0f
        for (i in a.samples.indices step 2) {
            val j = if (reverse) b.samples.size - i - 2 else i
            val x = a.samples[i] - b.samples[j] - dx
            val y = a.samples[i + 1] - b.samples[j + 1] - dy
            squared += x * x + y * y
        }
        return sqrt(squared / SHAPE_SAMPLES)
    }

    private fun coordinate(points: FloatArray, offset: Int, t: Float): Float {
        val u = 1f - t
        return u * u * u * points[offset] + 3 * u * u * t * points[offset + 2] +
            3 * u * t * t * points[offset + 4] + t * t * t * points[offset + 6]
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
                val x = coordinate(points, i, t)
                val y = coordinate(points, i + 1, t)
                if (x < 0f || x >= frame.width || y < 0f || y >= frame.height) return false
                val observation = depth[(y.toInt() + offsetY) * stride + x.toInt() + offsetX]
                if (!observation.isFinite() || abs(observation - meters) > 0.04f + 0.04f * meters) return false
            }
        }
        return true
    }

    private companion object {
        const val MAX_GAP_NS = 500_000_000L
        const val SHAPE_SAMPLES = 16
        const val MAX_CENTROID_SHIFT_PX = 65f
        const val MAX_SHAPE_ERROR_PX = 12f
        const val MAX_BLEND_PX = 4f
    }
}
