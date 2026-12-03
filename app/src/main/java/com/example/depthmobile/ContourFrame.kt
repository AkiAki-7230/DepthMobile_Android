package com.example.depthmobile

import android.graphics.Path
import android.graphics.PathMeasure

internal sealed class ContourFrame(val width: Int, val height: Int) {
    class Raster(width: Int, height: Int, val rgba: ByteArray, val labels: FloatArray) :
        ContourFrame(width, height)

    class Vector(
        width: Int,
        height: Int,
        val modelWidth: Int,
        val modelHeight: Int,
        val curves: List<Curve>
    ) : ContourFrame(width, height) {
        companion object {
            // JNI format: width, height, then [meters, confidence, piece count, start,
            // (first control, second control, end) ...] with two floats per point.
            fun decode(data: FloatArray, modelWidth: Int, modelHeight: Int): Vector {
                require(data.size >= 2)
                val width = data[0].toInt()
                val height = data[1].toInt()
                require(width in 1..modelWidth && height in 1..modelHeight)
                val curves = mutableListOf<Curve>()
                val measure = PathMeasure()
                val midpoint = FloatArray(2)
                var index = 2
                while (index < data.size) {
                    require(data.size - index >= 5)
                    val meters = data[index++]
                    val confidence = data[index++]
                    val pieces = data[index++].toInt()
                    require(pieces in 1..((data.size - index - 2) / 6))
                    val path = Path()
                    path.moveTo(data[index++], data[index++])
                    repeat(pieces) {
                        path.cubicTo(
                            data[index++], data[index++], data[index++],
                            data[index++], data[index++], data[index++]
                        )
                    }
                    measure.setPath(path, false)
                    val length = measure.length
                    if (measure.getPosTan(length * 0.5f, midpoint, null)) {
                        curves.add(Curve(path, meters, confidence, length, midpoint[0], midpoint[1]))
                    }
                }
                return Vector(width, height, modelWidth, modelHeight, curves)
            }
        }
    }

    data class Curve(
        val path: Path,
        val meters: Float,
        val confidence: Float,
        val length: Float,
        val labelX: Float,
        val labelY: Float
    )
}
