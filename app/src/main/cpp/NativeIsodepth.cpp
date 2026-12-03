#include "DepthLetterbox.h"
#include "IsodepthGeometry.h"

#include <jni.h>

extern "C" JNIEXPORT jfloatArray JNICALL
Java_com_example_depthmobile_NativeContour_reconstructIsodepth(
        JNIEnv* env, jobject, jfloatArray depth, jint width, jint height,
        jint sourceWidth, jint sourceHeight, jfloatArray levels) {
    if (depth == nullptr || levels == nullptr || width <= 0 || height <= 0 ||
        sourceWidth <= 0 || sourceHeight <= 0 ||
        static_cast<jlong>(width) * height != env->GetArrayLength(depth)) {
        return env->NewFloatArray(0);
    }
    std::vector<float> samples(env->GetArrayLength(depth));
    std::vector<float> distances(env->GetArrayLength(levels));
    if (distances.empty() || distances.size() > 24) return env->NewFloatArray(0);
    env->GetFloatArrayRegion(depth, 0, samples.size(), samples.data());
    env->GetFloatArrayRegion(levels, 0, distances.size(), distances.data());
    if (env->ExceptionCheck()) return nullptr;

    const auto region = depthLetterboxRegion(sourceWidth, sourceHeight, width, height);
    const auto curves = isodepth::reconstruct(samples.data(), width, height, region, distances);
    // The renderer receives continuous coordinates relative to unpadded image content.
    std::vector<float> result{static_cast<float>(region.right - region.left),
                              static_cast<float>(region.bottom - region.top)};
    const auto addPoint = [&](isodepth::Point p) {
        result.push_back(p.x - region.left + 0.5f);
        result.push_back(p.y - region.top + 0.5f);
    };
    for (const auto& curve : curves) {
        result.push_back(curve.meters);
        result.push_back(curve.confidence);
        result.push_back(static_cast<float>(curve.pieces.size()));
        addPoint(curve.start);
        for (const auto& piece : curve.pieces) {
            addPoint(piece.firstControl);
            addPoint(piece.secondControl);
            addPoint(piece.end);
        }
    }
    const auto size = static_cast<jsize>(result.size());
    jfloatArray output = env->NewFloatArray(size);
    if (output != nullptr) env->SetFloatArrayRegion(output, 0, size, result.data());
    return output;
}
