#include "DepthLetterbox.h"
#include "IsodepthGeometry.h"
#include "IsodepthSpline.h"

#include <algorithm>
#include <cmath>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {

using isodepth::Point;
using isodepth::Region;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template <typename Function>
std::vector<float> grid(int width, int height, Function valueAt) {
    std::vector<float> values(width * height);
    for (int y = 0; y < height; ++y) {
        for (int x = 0; x < width; ++x) values[y * width + x] = valueAt(x, y);
    }
    return values;
}

template <typename Function>
void sampleCurve(const isodepth::Curve& curve, Function check) {
    Point start = curve.start;
    for (const auto& piece : curve.pieces) {
        for (int i = 0; i <= 16; ++i) {
            const float t = i / 16.0f;
            check(isodepth::cubicAt(start, piece, t));
        }
        start = piece.end;
    }
}

void tiltedPlane() {
    constexpr int width = 97, height = 97;
    const auto inverse = [](float x, float y) { return 0.18f + 0.007f*x + 0.003f*y; };
    const auto depth = grid(width, height, [&](int x, int y) { return 1.0f / inverse(x, y); });
    const auto curves = isodepth::reconstruct(depth.data(), width, height, {0, 0, width, height},
                                              {1.0f, 1.5f, 2.0f, 3.0f});
    require(curves.size() == 4, "Expected one joined line per depth level");
    for (const auto& curve : curves) {
        require(curve.confidence > 0.99f && !curve.pieces.empty(), "Plane fit is incomplete");
        sampleCurve(curve, [&](Point p) {
            require(std::abs(inverse(p.x, p.y) * curve.meters - 1.0f) < 1e-5f,
                    "Plane curve departed from the analytic isodepth line");
        });
    }
}

void seamAndLetterbox() {
    constexpr int size = 97;
    const Region region = depthLetterboxRegion(97, 65, size, size);
    require(region.left == 0 && region.top == 16 && region.right == 97 && region.bottom == 81,
            "Unexpected letterbox region");
    const auto depth = grid(size, size, [&](int, int y) {
        if (y < region.top || y >= region.bottom) return std::numeric_limits<float>::quiet_NaN();
        return 1.0f / (0.25f + (y - region.top) / 128.0f);
    });
    const auto curves = isodepth::reconstruct(depth.data(), size, size, region, {2.0f});
    require(curves.size() == 1, "A contour on a shared seam was lost or duplicated");
    sampleCurve(curves.front(), [](Point p) {
        require(std::abs(p.y - 48.0f) < 0.001f, "Seam contour is misplaced");
    });
    const auto& curve = curves.front();
    require(std::abs(curve.start.x - curve.pieces.back().end.x) > 95.9f,
            "Seam contour did not cover full width");
}

void depthDiscontinuities() {
    constexpr int size = 97;
    const Region bounds{0, 0, size, size};
    const auto step = grid(size, size, [](int x, int) { return x < 43 ? 1.0f : 3.0f; });
    require(isodepth::reconstruct(step.data(), size, size, bounds, {2.0f}).empty(),
            "A false 2 m contour was drawn at an occlusion boundary");
    const auto flat = grid(size, size, [](int, int) { return 2.0f; });
    require(isodepth::reconstruct(flat.data(), size, size, bounds, {2.0f}).empty(),
            "An arbitrary contour was drawn on a constant-depth patch");
    const auto occluded = grid(size, size, [](int x, int y) {
        if (y >= 40 && y <= 55) return std::numeric_limits<float>::quiet_NaN();
        return 1.0f / (0.25f + x / 128.0f);
    });
    const auto curves = isodepth::reconstruct(occluded.data(), size, size, bounds, {2.0f});
    require(curves.size() == 2, "Expected separate curves on either side of missing depth");
    for (const auto& curve : curves) {
        sampleCurve(curve, [](Point p) {
            require(p.y < 40.0f || p.y > 55.0f, "A curve bridged the missing depth");
        });
    }
}

void curvedSurface() {
    constexpr int size = 129;
    const auto radius = [](float x, float y) { return std::hypot(x - 64.0f, y - 64.0f); };
    const auto depth = grid(size, size, [&](int x, int y) {
        const float r = radius(x, y);
        return 1.0f / (0.36f + r*r / 6400.0f);
    });
    const auto curves = isodepth::reconstruct(depth.data(), size, size, {0, 0, size, size}, {2.0f});
    require(!curves.empty(), "A curved depth surface returned no geometry");
    float minX = size, maxX = 0.0f, minY = size, maxY = 0.0f;
    for (const auto& curve : curves) {
        sampleCurve(curve, [&](Point p) {
            require(std::abs(radius(p.x, p.y) - std::sqrt(896.0f)) < 2.5f,
                    "Curved contour departed from its analytic radius");
            minX = std::min(minX, p.x);
            minY = std::min(minY, p.y);
            maxX = std::max(maxX, p.x);
            maxY = std::max(maxY, p.y);
        });
    }
    require(maxX - minX > 55.0f && maxY - minY > 55.0f, "Curved geometry covers too little of the surface");
}

void wholeChainSpline() {
    const std::vector<Point> chain{{0, 0}, {10, 2}, {20, 6}, {30, 12}, {40, 20}};
    isodepth::Curve output{2.0f, 1.0f, chain.front(), {}};
    require(isodepth::fitSpline(chain, false, output) && output.spline, "Spline fit did not run");
    require(std::hypot(output.start.x, output.start.y) < 1e-5f, "Spline moved its first endpoint");
    const auto finish = output.pieces.back().end;
    require(std::hypot(finish.x - 40.0f, finish.y - 20.0f) < 1e-5f, "Spline moved its last endpoint");
    const auto& first = output.pieces.front();
    const float cross = (first.firstControl.x - output.start.x) * (first.end.y - output.start.y) -
                        (first.firstControl.y - output.start.y) * (first.end.x - output.start.x);
    require(std::abs(cross) > 0.01f, "Expected a genuinely curved piece");

    std::vector<Point> loop;
    for (int i = 0; i < 24; ++i) {
        const float angle = i * 6.2831853f / 24;
        loop.push_back({64 + 30 * std::cos(angle), 64 + 30 * std::sin(angle)});
    }
    loop.push_back(loop.front());
    require(isodepth::fitSpline(loop, true, output), "Periodic spline fit did not run");
    const auto& incoming = output.pieces.back();
    const auto& outgoing = output.pieces.front();
    require(std::hypot(output.start.x - incoming.end.x, output.start.y - incoming.end.y) < 1e-4f,
            "Periodic spline did not close");
    require(std::hypot(outgoing.firstControl.x - output.start.x - (incoming.end.x - incoming.secondControl.x),
                       outgoing.firstControl.y - output.start.y - (incoming.end.y - incoming.secondControl.y)) < 1e-4f,
            "Periodic spline has a tangent discontinuity");

    const auto circle = grid(129, 129, [](int x, int y) {
        const float r = std::hypot(x - 64.0f, y - 64.0f);
        return 1.0f / (0.36f + r*r / 6400.0f);
    });
    const auto segments = isodepth::reconstruct(circle.data(), 129, 129, {0, 0, 129, 129}, {2.0f},
                                                 isodepth::Method::Segments);
    const auto linked = isodepth::reconstruct(circle.data(), 129, 129, {0, 0, 129, 129}, {2.0f},
                                               isodepth::Method::Linked);
    require(segments.size() > linked.size(), "Association did not reduce segment count");
    for (const auto& curve : linked) require(!curve.spline, "Linked ablation unexpectedly fits splines");
}

}  // namespace

int main() {
    try {
        tiltedPlane();
        seamAndLetterbox();
        depthDiscontinuities();
        curvedSurface();
        wholeChainSpline();
        std::cout << "Passed: metric plane, letterbox seam, occlusion, curved surface and whole-chain spline\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
