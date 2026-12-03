package com.example.depthmobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class VectorContoursTest {
    @Test
    fun ignoresEmptyAndBadCurvesWithoutDiscardingValidGeometry() {
        val record = floatArrayOf(2f, 0.9f, 1f, 2f, 3f, 4f, 3f, 6f, 3f, 8f, 3f)
        val empty = floatArrayOf(1f, 0.8f, 0f, 5f, 5f)
        val bad = record.copyOf().apply { this[6] = Float.NaN }
        val tail = floatArrayOf(2f, 0.9f, 2f, 2f, 3f)
        val vector = VectorContours.decode(floatArrayOf(20f, 20f) + empty + bad + record + tail, 20, 20)
        assertEquals(1, vector?.curves?.size)
        assertNull(VectorContours.decode(floatArrayOf(Float.NaN, 20f), 20, 20))
    }

    @Test
    fun keepsIdentityAndSmoothsAReversedCurve() {
        val tracker = CurveTracker()
        val depth = FloatArray(400) { 2f }
        val first = tracker.update(frame(line(4f)), depth, 20, 100_000_000).curves.single()
        val secondCurve = line(5f).let { it.copy(points = it.reversed()) }
        val second = tracker.update(frame(secondCurve), depth, 20, 200_000_000).curves.single()
        assertEquals(first.id, second.id)
        assertTrue(second.smoothed)
        assertEquals(4.65f, second.points[1], 0.0001f)
        assertEquals(2f, second.points[0], 0f)
    }

    @Test
    fun skipsSmoothingWithoutCurrentDepthSupportAndNeverCarriesMissingCurves() {
        val tracker = CurveTracker()
        val first = tracker.update(frame(line(4f)), FloatArray(400) { 2f }, 20, 100_000_000).curves.single()
        val depth = FloatArray(400) { Float.NaN }.apply { fill(2f, 5 * 20, 6 * 20) }
        val second = tracker.update(frame(line(5f)), depth, 20, 200_000_000).curves.single()
        assertEquals(first.id, second.id)
        assertFalse(second.smoothed)
        assertEquals(5f, second.points[1], 0f)
        assertTrue(tracker.update(VectorContours(20, 20, emptyList()), depth, 20, 300_000_000).curves.isEmpty())
        val recovered = tracker.update(frame(line(5f)), depth, 20, 400_000_000).curves.single()
        assertNotEquals(first.id, recovered.id)
        val afterGap = tracker.update(frame(line(5f)), depth, 20, 1_000_000_000).curves.single()
        assertNotEquals(recovered.id, afterGap.id)
    }

    private fun frame(curve: VectorCurve) = VectorContours(20, 20, listOf(curve))

    private fun line(y: Float) = VectorCurve(2f, 0.9f, floatArrayOf(2f, y, 5f, y, 8f, y, 11f, y))
}
