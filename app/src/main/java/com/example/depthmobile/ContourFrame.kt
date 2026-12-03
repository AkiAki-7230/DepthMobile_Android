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
            fun fromGeometry(geometry: VectorContours, modelWidth: Int, modelHeight: Int): Vector {
                val curves = mutableListOf<Curve>()
                val measure = PathMeasure()
                val midpoint = FloatArray(2)
                for (curve in geometry.curves) {
                    val points = curve.points
                    val path = Path()
                    path.moveTo(points[0], points[1])
                    for (index in 2 until points.size step 6) {
                        path.cubicTo(
                            points[index], points[index + 1], points[index + 2],
                            points[index + 3], points[index + 4], points[index + 5]
                        )
                    }
                    measure.setPath(path, false)
                    val length = measure.length
                    if (measure.getPosTan(length * 0.5f, midpoint, null)) {
                        curves.add(Curve(path, curve.meters, curve.confidence, length, midpoint[0], midpoint[1]))
                    }
                }
                return Vector(geometry.width, geometry.height, modelWidth, modelHeight, curves)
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
