package com.example.depthmobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ContourDepthStabilizerTest {
    private val size = ContourDepthStabilizer.SAMPLE_SIZE
    private fun image(shift: Int = 0) = IntArray(size * size) {
        if ((it % size + shift) % 8 < 4) 20 else 200
    }

    @Test
    fun smoothsStaticDepthUsingElapsedTimeAndKeepsInvalidAndLargeChangesCurrent() {
        val filter = ContourDepthStabilizer()
        filter.update(floatArrayOf(5f, 5f, 5f), image(), 100_000_000L)
        val source = floatArrayOf(5.5f, Float.NaN, 8f)
        val result = filter.update(source, image(), 460_000_000L)
        assertEquals("stable", result.gate)
        assertEquals(0.2f, result.alpha, 0.005f)
        assertEquals(5.1f, result.depth[0], 0.005f)
        assertEquals(5.5f, source[0], 0f)
        assertTrue(result.depth[1].isNaN())
        assertEquals(8f, result.depth[2], 0f)
    }

    @Test
    fun resetsOnImageMotionLowTextureAndTimestampGap() {
        val filter = ContourDepthStabilizer()
        filter.update(floatArrayOf(5f), image(), 100_000_000L)
        val moving = filter.update(floatArrayOf(5.5f), image(1), 200_000_000L)
        assertEquals("image_change", moving.gate)
        assertEquals(5.5f, moving.depth[0], 0f)
        val delayed = filter.update(floatArrayOf(5.8f), image(1), 800_000_000L)
        assertEquals("timestamp_gap", delayed.gate)
        assertEquals(5.8f, delayed.depth[0], 0f)
        val uniform = IntArray(size * size) { 100 }
        filter.update(floatArrayOf(5f), uniform, 900_000_000L)
        val lowTexture = filter.update(floatArrayOf(5.5f), uniform, 1_000_000_000L)
        assertEquals("low_texture", lowTexture.gate)
        assertEquals(5.5f, lowTexture.depth[0], 0f)
    }
}
