package com.example.depthmobile

import android.os.Build
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.sqrt

/** Exercises the geometry library packaged in the debug APK on known inputs. */
internal object IsodepthNativeValidation {
    fun run(report: File) {
        val checks = linkedMapOf<String, () -> Unit>(
            "metric_plane" to ::plane,
            "letterbox_seam" to ::letterbox,
            "depth_discontinuity" to ::discontinuity,
            "missing_observations" to ::missing,
            "curved_surface" to ::circle
        )
        val results = checks.map { (name, verify) ->
            try {
                verify()
                JSONObject().put("name", name).put("passed", true)
            } catch (error: Throwable) {
                if (error !is Exception && error !is LinkageError) throw error
                JSONObject().put("name", name).put("passed", false).put("error", error.toString())
            }
        }
        val data = JSONObject().put("manufacturer", Build.MANUFACTURER).put("model", Build.MODEL)
            .put("passed", results.all { it.getBoolean("passed") }).put("checks", JSONArray(results))
        val draft = File(report.parentFile, "${report.name}.partial")
        draft.writeText(data.toString(2))
        check(draft.renameTo(report))
    }

    private fun plane() {
        val levels = floatArrayOf(1f, 1.5f, 2f, 3f)
        val curves = reconstruct(97, levels) { x, y -> 1f / (0.18f + 0.007f * x + 0.003f * y) }.curves
        check(curves.map { it.meters }.sorted() == levels.toList())
        for (curve in curves) {
            check(curve.confidence > 0.99f)
            visit(curve) { x, y -> check(abs((0.18f + 0.007f * x + 0.003f * y) * curve.meters - 1f) < 1e-5f) }
        }
    }

    private fun letterbox() {
        val geometry = reconstruct(97, floatArrayOf(2f), sourceHeight = 65) { _, y ->
            if (y in 16..80) 1f / (0.25f + (y - 16f) / 128) else Float.NaN
        }
        check(geometry.width == 97 && geometry.height == 65)
        val curve = geometry.curves.single()
        visit(curve) { _, y -> check(abs(y - 32f) < 0.001f) }
        check(abs(curve.points.first() - curve.points[curve.points.size - 2]) > 95.9f)
    }

    private fun discontinuity() {
        check(reconstruct(97, floatArrayOf(2f)) { x, _ -> if (x < 43) 1f else 3f }.curves.isEmpty())
        check(reconstruct(97, floatArrayOf(2f)) { _, _ -> 2f }.curves.isEmpty())
    }

    private fun missing() {
        val curves = reconstruct(97, floatArrayOf(2f)) { x, y ->
            if (y in 40..55) Float.NaN else 1f / (0.25f + x / 128f)
        }.curves
        check(curves.size == 2)
        curves.forEach { curve -> visit(curve) { _, y -> check(y < 40f || y > 55f) } }
    }

    private fun circle() {
        val curves = reconstruct(129, floatArrayOf(2f)) { x, y ->
            val radius = hypot(x - 64f, y - 64f)
            1f / (0.36f + radius * radius / 6400f)
        }.curves
        check(curves.isNotEmpty())
        var minX = 129f
        var maxX = 0f
        var minY = 129f
        var maxY = 0f
        for (curve in curves) visit(curve) { x, y ->
            check(abs(hypot(x - 64f, y - 64f) - sqrt(896f)) < 2.5f)
            minX = minOf(minX, x)
            maxX = maxOf(maxX, x)
            minY = minOf(minY, y)
            maxY = maxOf(maxY, y)
        }
        check(maxX - minX > 55f && maxY - minY > 55f)
    }

    private fun reconstruct(
        size: Int, levels: FloatArray, sourceHeight: Int = size, fill: (Int, Int) -> Float
    ): VectorContours {
        val depth = FloatArray(size * size) { fill(it % size, it / size) }
        return checkNotNull(VectorContours.decode(
            NativeContour.reconstructIsodepth(depth, size, size, size, sourceHeight, levels), size, size
        ))
    }

    private fun visit(curve: VectorCurve, checkPoint: (Float, Float) -> Unit) {
        val points = curve.points
        for (index in 0 until points.size - 2 step 6) {
            for (sample in 0..16) {
                val t = sample / 16f
                val u = 1f - t
                fun component(axis: Int) = u * u * u * points[index + axis] + 3 * u * u * t * points[index + 2 + axis] +
                    3 * u * t * t * points[index + 4 + axis] + t * t * t * points[index + 6 + axis] - 0.5f
                checkPoint(component(0), component(1))
            }
        }
    }
}
