#pragma once

#include "IsodepthGeometry.h"

namespace isodepth {

// Fits the complete chain with regularized cubic B-splines. Open chains
// interpolate their endpoints, and closed chains use a periodic basis.
bool fitSpline(const std::vector<Point>& chain, bool closed, Curve& output);

Point cubicAt(Point start, const Cubic& piece, double t);

}  // namespace isodepth
