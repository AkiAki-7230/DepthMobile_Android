package com.example.depthmobile

import android.graphics.Bitmap
import android.os.Build
import android.os.SystemClock
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

/** Writes a bounded debug session. Only the camera analyzer touches the session files. */
internal class ContourCapture(private val root: File, private val status: (String) -> Unit) {
    private val requested = AtomicBoolean(false)
    private var session: File? = null
    private var frame = 0
    private var lastTimestampNs: Long? = null
    private val tracker = CurveTracker()

    val isRequested: Boolean get() = requested.get()

    fun request() = requested.compareAndSet(false, true)

    fun record(
        bitmap: Bitmap, depth: FloatArray, width: Int, height: Int, levels: FloatArray,
        timestampNs: Long, inferenceMs: Long, undistorted: Boolean,
        legacy: () -> ContourFrame.Raster, spline: () -> VectorContours?,
        stabilized: ContourDepthStabilizer.Result?, depthFilterMs: Double,
        gatedSpline: (FloatArray) -> VectorContours?
    ) {
        if (stabilized == null || !isRequested ||
            lastTimestampNs?.let { timestampNs - it in 0 until INTERVAL_NS } == true) return
        try {
            val destination = session ?: createSession()
            val methods = listOf("legacy", "spline", "spline_gated_depth")
            val first = frame % methods.size
            val order = methods.drop(first) + methods.take(first)
            val durations = JSONObject()
            var raster: ContourFrame.Raster? = null
            var vectors: VectorContours? = null
            var gatedVectors: VectorContours? = null
            for (method in order) {
                val started = SystemClock.elapsedRealtimeNanos()
                when (method) {
                    "legacy" -> raster = legacy()
                    "spline" -> vectors = spline()
                    "spline_gated_depth" -> gatedVectors = gatedSpline(stabilized.depth)
                }
                durations.put(method, (SystemClock.elapsedRealtimeNanos() - started) / 1e6)
            }
            val raw = checkNotNull(vectors) { "Spline reconstruction returned no payload" }
            val old = checkNotNull(raster)
            val started = SystemClock.elapsedRealtimeNanos()
            val tracked = tracker.update(raw, depth, width, timestampNs)
            durations.put("tracking", (SystemClock.elapsedRealtimeNanos() - started) / 1e6)
            val gated = checkNotNull(gatedVectors) { "Gated spline reconstruction returned no payload" }
            durations.put("depth_stabilization", depthFilterMs)

            val stem = frame.toString().padStart(3, '0')
            val temporary = File(destination, ".$stem.partial")
            check(temporary.mkdir())
            temporary.resolve("depth.f32").writeBytes(ByteBuffer.allocate(depth.size * 4)
                .order(ByteOrder.LITTLE_ENDIAN).apply { asFloatBuffer().put(depth) }.array())
            temporary.resolve("gated_depth.f32").writeBytes(ByteBuffer.allocate(stabilized.depth.size * 4)
                .order(ByteOrder.LITTLE_ENDIAN).apply { asFloatBuffer().put(stabilized.depth) }.array())
            temporary.resolve("rgb.jpg").outputStream().use { check(bitmap.compress(Bitmap.CompressFormat.JPEG, 95, it)) }
            temporary.resolve("legacy.rgba").writeBytes(old.rgba)
            val metadata = JSONObject()
                .put("frame", frame).put("camera_timestamp_ns", timestampNs)
                .put("inference_ms", inferenceMs).put("processing_order", JSONArray(order.toList()))
                .put("contour_ms", durations).put("depth_width", width).put("depth_height", height)
                .put("rgb_width", bitmap.width).put("rgb_height", bitmap.height).put("undistorted", undistorted)
                .put("roi", JSONArray(listOf((width - raw.width) / 2, (height - raw.height) / 2, raw.width, raw.height)))
                .put("levels_m", JSONArray(levels.toList()))
                .put("legacy_width", old.width).put("legacy_height", old.height)
                .put("legacy_labels", JSONArray(old.labels.map { if (it.isFinite()) it else null }))
                .put("tracking_diagnostics_version", 2)
                .put("spline", encode(raw)).put("tracked", encode(tracked))
                .put("depth_gate", stabilized.gate).put("depth_alpha", stabilized.alpha)
                .put("spline_gated_depth", encode(gated))
            temporary.resolve("frame.json").writeText(metadata.toString())
            check(temporary.renameTo(File(destination, stem)))
            lastTimestampNs = timestampNs
            frame++
            if (frame == FRAME_COUNT) {
                destination.resolve("complete").writeText("$FRAME_COUNT\n")
                finish("$FRAME_COUNT 帧 · ${destination.name}")
            }
        } catch (error: Exception) {
            Log.e("DEPTH_CAPTURE", "Capture stopped after $frame frames", error)
            finish("采集失败，已保存 $frame 帧")
        } catch (error: LinkageError) {
            Log.e("DEPTH_CAPTURE", "Capture stopped after $frame frames", error)
            finish("采集失败，已保存 $frame 帧")
        }
    }

    private fun createSession(): File {
        val folder = File(root, "${System.currentTimeMillis()}-${UUID.randomUUID().toString().take(8)}")
        check(folder.mkdirs())
        folder.resolve("session.json").writeText(JSONObject()
            .put("format_version", 1).put("planned_frames", FRAME_COUNT)
            .put("manufacturer", Build.MANUFACTURER).put("model", Build.MODEL)
            .put("device", Build.DEVICE).put("sdk", Build.VERSION.SDK_INT)
            .put("created_unix_ms", System.currentTimeMillis()).toString())
        session = folder
        status("正在采集 $FRAME_COUNT 帧")
        return folder
    }

    private fun finish(message: String) {
        Log.i("DEPTH_CAPTURE", message)
        session = null
        frame = 0
        lastTimestampNs = null
        tracker.reset()
        requested.set(false)
        status(message)
    }

    private fun encode(frame: VectorContours) = JSONArray(frame.curves.map { curve ->
        JSONObject().put("meters", curve.meters).put("confidence", curve.confidence)
            .put("points", JSONArray(curve.points.toList())).put("id", curve.id).put("smoothed", curve.smoothed)
            .put("tracking_outcome", curve.trackingOutcome)
    })

    private companion object {
        const val FRAME_COUNT = 20
        const val INTERVAL_NS = 250_000_000L
    }
}
