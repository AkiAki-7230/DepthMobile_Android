package com.example.depthmobile

import android.Manifest
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.media.AudioManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.util.Size
import android.view.Gravity
import android.widget.Button
import android.widget.FrameLayout
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.example.depthmobile.view.DepthOverlayView
import java.io.File
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private lateinit var previewView: PreviewView
    private lateinit var depthOverlay: DepthOverlayView
    private val cameraExecutor = Executors.newSingleThreadExecutor()
    private val obstacleAlerter by lazy { ObstacleAlerter(this) }
    private var undistortCameraInput = false
    private var depthAnalyzer: DepthAnalyzer? = null
    private var useLegacyContours = false
    private var contourCapture: ContourCapture? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        val metricCalibration = AppDepthMetricCalibration.load(assets)
        try {
            Log.d("NCNN", NativeNcnn.initialize(assets))
            val scaleConfigured = NativeNcnn.setDepthScaleCorrection(
                metricCalibration.correctionScale
            )
            if (!scaleConfigured) {
                NativeNcnn.setDepthScaleCorrection(1.0f)
            }
            Log.d(
                "DEPTH_CALIBRATION",
                "configured=$scaleConfigured scale=${metricCalibration.correctionScale} " +
                    "source=${metricCalibration.source} samples=${metricCalibration.sampleCount} " +
                    "heldOutDevices=${metricCalibration.heldOutDeviceCount}"
            )
        } catch (error: Throwable) {
            Log.e("NCNN", "Unable to initialise the depth model", error)
        }

        val calibration = AppCameraCalibration.rearCameraFor(Build.MANUFACTURER, Build.MODEL)
        undistortCameraInput = calibration?.let {
            NativeCalibration.configure(
                it.referenceWidth,
                it.referenceHeight,
                it.fx,
                it.fy,
                it.cx,
                it.cy,
                it.distortion
            )
        } ?: false
        Log.d(
            "CAMERA_CALIBRATION",
            "device=${Build.MANUFACTURER}/${Build.MODEL} matched=${calibration != null} " +
                "configured=$undistortCameraInput"
        )

        previewView = findViewById(R.id.previewView)
        depthOverlay = findViewById(R.id.depthOverlay)
        useLegacyContours = savedInstanceState?.getBoolean(LEGACY_STATE)
            ?: (intent.getStringExtra("contours") == "legacy")
        findViewById<Button>(R.id.btnContourMode).apply {
            text = contourModeLabel()
            setOnClickListener {
                useLegacyContours = !useLegacyContours
                depthAnalyzer?.useLegacyContours = useLegacyContours
                text = contourModeLabel()
            }
        }
        val debug = (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0
        val captureDirectory = if (debug) getExternalFilesDir(null) else null
        if (captureDirectory != null) {
            val capture = ContourCapture(File(captureDirectory, "isodepth-captures")) { message ->
                runOnUiThread { if (!isDestroyed) Toast.makeText(this, message, Toast.LENGTH_SHORT).show() }
            }
            contourCapture = capture
            val density = resources.displayMetrics.density
            val button = Button(this).apply {
                text = "采集 20 帧"
                elevation = 4 * density
                setOnClickListener { capture.request() }
            }
            val layout = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM or Gravity.START
            ).apply {
                marginStart = (16 * density + 0.5f).toInt()
                bottomMargin = marginStart
            }
            (depthOverlay.parent as FrameLayout).addView(button, layout)
            if (intent.getBooleanExtra("capture_contours", false) && savedInstanceState == null) capture.request()
            val validationId = intent.getStringExtra("validate_contours")
            if (savedInstanceState == null && validationId?.matches(Regex("[0-9]{13}")) == true) {
                cameraExecutor.execute {
                    try {
                        IsodepthNativeValidation.run(File(captureDirectory, "isodepth-check-$validationId.json"))
                    } catch (error: Exception) {
                        Log.e("DEPTH_CONTOUR", "Unable to save validation report", error)
                    }
                }
            }
        }
        volumeControlStream = AudioManager.STREAM_MUSIC
        depthOverlay.postDelayed({ obstacleAlerter.playStartupCheck() }, 700L)

        // 标定按钮
        findViewById<Button>(R.id.btnCalibration).setOnClickListener {
            startActivity(Intent(this, CalibrationActivity::class.java))
        }

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startCamera()
        } else {
            ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.CAMERA), CAMERA_PERMISSION_REQUEST)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == CAMERA_PERMISSION_REQUEST &&
            grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED
        ) {
            startCamera()
        }
    }

    private fun startCamera() {
        val providerFuture = ProcessCameraProvider.getInstance(this)
        providerFuture.addListener({
            try {
                val provider = providerFuture.get()
                val preview = Preview.Builder()
                    .setTargetRotation(previewView.display.rotation)
                    .build()
                    .also { it.setSurfaceProvider(previewView.surfaceProvider) }

                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    // YOLO26n-depth letterboxes this frame to 384x384 in native code. Requesting
                    // a nearby 4:3 analysis size avoids converting pixels the model cannot use.
                    .setResolutionSelector(
                        ResolutionSelector.Builder()
                            .setResolutionStrategy(
                                ResolutionStrategy(
                                    Size(384, 288),
                                    ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER
                                )
                            )
                            .build()
                    )
                    .setTargetRotation(previewView.display.rotation)
                    .build()
                    .also {
                        it.setAnalyzer(
                            cameraExecutor,
                            DepthAnalyzer(
                                overlayView = depthOverlay,
                                visualizationStyle = DepthVisualizationStyle(
                                    contourLevels = 5,
                                    lineOpacity = 180,
                                    lineThicknessPx = 1,
                                    labelOpacity = 220,
                                    labelTextSizeSp = 12f,
                                    showDepthLabels = true,
                                    contourRenderScale = 1,
                                    showStructuralDetails = false,
                                    structuralDetailOpacity = 120,
                                    maximumStructuralDetails = 2
                                ),
                                obstacleAlerter = obstacleAlerter,
                                undistortCameraInput = undistortCameraInput,
                                useLegacyContours = useLegacyContours,
                                profileContours = (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0 &&
                                    intent.getBooleanExtra("profile_contours", false),
                                temporalContours = intent.getStringExtra("contours") != "spline_raw",
                                stabilizeContourDepth = intent.getBooleanExtra("stabilize_contour_depth", false),
                                capture = contourCapture
                            ).also { analyzer -> depthAnalyzer = analyzer }
                        )
                    }

                provider.unbindAll()
                provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
            } catch (error: Throwable) {
                Log.e("CAMERA", "Unable to bind camera use cases", error)
            }
        }, ContextCompat.getMainExecutor(this))
    }

    override fun onDestroy() {
        cameraExecutor.shutdownNow()
        obstacleAlerter.release()
        super.onDestroy()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(LEGACY_STATE, useLegacyContours)
    }

    private fun contourModeLabel(): CharSequence =
        when {
            useLegacyContours -> getText(R.string.contours_legacy)
            intent.getStringExtra("contours") == "spline_raw" -> "${getText(R.string.contours_spline)} · 无跟踪"
            else -> getText(R.string.contours_spline)
        }

    private companion object {
        const val CAMERA_PERMISSION_REQUEST = 100
        const val LEGACY_STATE = "legacy_contours"
    }
}
