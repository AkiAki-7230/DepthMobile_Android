#pragma once

#include <vector>

namespace isodepth {

struct Point {
    float x;
    float y;
};

// Depth-map sample indices. The right and bottom limits are exclusive.
struct Region {
    int left;
    int top;
    int right;
    int bottom;
};

struct Cubic {
    Point firstControl;
    Point secondControl;
    Point end;
};

enum class Method { Segments, Linked, Spline };

struct Curve {
    float meters;
    float confidence;
    Point start;
    std::vector<Cubic> pieces;
    bool spline = false;
};

// Under the pinhole/axial-depth model, a plane has affine inverse depth in
// image coordinates. Fit that affine function directly, with intrinsics
// absorbed into its coefficients. Curves are expressed in depth-map pixels.
std::vector<Curve> reconstruct(
        const float* depth, int width, int height, Region region,
        const std::vector<float>& levels, Method method = Method::Spline);

}  // namespace isodepth
