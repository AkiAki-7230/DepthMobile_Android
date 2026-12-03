#include "IsodepthSpline.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <utility>

namespace isodepth {
namespace {

constexpr double kRegularization = 0.15;
constexpr double kMaximumDisplacement = 2.5;

struct ArcLength {
    const std::vector<Point>& points;
    std::vector<double> cumulative;

    explicit ArcLength(const std::vector<Point>& chain) : points(chain), cumulative(chain.size(), 0.0) {
        for (std::size_t i = 1; i < points.size(); ++i) {
            cumulative[i] = cumulative[i - 1] +
                    std::hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y);
        }
    }

    Point at(double fraction) const {
        const double length = fraction * cumulative.back();
        const auto it = std::upper_bound(cumulative.begin(), cumulative.end(), length);
        if (it == cumulative.end()) return points.back();
        const auto i = static_cast<std::size_t>(it - cumulative.begin());
        const double t = (length - cumulative[i - 1]) / (cumulative[i] - cumulative[i - 1]);
        return {static_cast<float>(points[i - 1].x + t * (points[i].x - points[i - 1].x)),
                static_cast<float>(points[i - 1].y + t * (points[i].y - points[i - 1].y))};
    }
};

using Term = std::pair<int, double>;
using Basis = std::array<Term, 5>;

Basis basis(int span, double t, int count, bool closed) {
    const double u = 1.0 - t;
    const double weights[] = {u*u*u/6, (4 - 6*t*t + 3*t*t*t)/6,
                              (4 - 6*u*u + 3*u*u*u)/6, t*t*t/6};
    Basis terms{};
    for (int i = 0; i < 4; ++i) {
        const int index = span + i - 1;
        if (closed) {
            terms[i] = {(index + count) % count, weights[i]};
        } else if (index == -1 || index == count) {
            // Linear extrapolation of one virtual control makes the uniform
            // spline interpolate each end control at the first/last knot.
            const int end = index < 0 ? 0 : count - 1;
            terms[i] = {end, 2 * weights[i]};
            terms[4] = {index < 0 ? 1 : count - 2, -weights[i]};
        } else {
            terms[i] = {index, weights[i]};
        }
    }
    return terms;
}

bool solve(std::vector<double>& normal, std::vector<std::array<double, 2>>& rhs) {
    const int count = static_cast<int>(rhs.size());
    for (int i = 0; i < count; ++i) {
        const double pivot = normal[i * count + i];
        if (pivot <= 1e-10) return false;
        for (int j = i + 1; j < count; ++j) {
            const double scale = normal[j * count + i] / pivot;
            if (scale == 0.0) continue;
            for (int k = i + 1; k < count; ++k) normal[j * count + k] -= scale * normal[i * count + k];
            for (int d = 0; d < 2; ++d) rhs[j][d] -= scale * rhs[i][d];
        }
    }
    for (int i = count - 1; i >= 0; --i) {
        for (int d = 0; d < 2; ++d) {
            for (int j = i + 1; j < count; ++j) rhs[i][d] -= normal[i * count + j] * rhs[j][d];
            rhs[i][d] /= normal[i * count + i];
        }
    }
    return true;
}

}  // namespace

Point cubicAt(Point start, const Cubic& piece, double t) {
    const double u = 1.0 - t;
    return {static_cast<float>(u*u*u*start.x + 3*u*u*t*piece.firstControl.x +
                              3*u*t*t*piece.secondControl.x + t*t*t*piece.end.x),
            static_cast<float>(u*u*u*start.y + 3*u*u*t*piece.firstControl.y +
                              3*u*t*t*piece.secondControl.y + t*t*t*piece.end.y)};
}

bool fitSpline(const std::vector<Point>& chain, bool closed, Curve& output) {
    if (chain.size() < 3) return false;
    const ArcLength arc(chain);
    const double length = arc.cumulative.back();
    if (length < 16) return false;
    const int count = std::clamp(static_cast<int>(std::ceil(length / 12)), 4, 64);
    const int spans = closed ? count : count - 1;
    const int samples = std::clamp(static_cast<int>(std::ceil(length / 2)), count * 3, 2048);
    std::vector<double> normal(count * count, 0.0);
    std::vector<std::array<double, 2>> controls(count, {0.0, 0.0});
    const auto add = [&](const auto& terms, Point reference, double weight) {
        for (const auto& a : terms) {
            controls[a.first][0] += weight * a.second * reference.x;
            controls[a.first][1] += weight * a.second * reference.y;
            for (const auto& b : terms) normal[a.first * count + b.first] += weight * a.second * b.second;
        }
    };
    for (int i = 0; i < samples; ++i) {
        const double fraction = (i + 0.5) / samples;
        const double position = fraction * spans;
        const int span = static_cast<int>(position);
        add(basis(span, position - span, count, closed), arc.at(fraction), 1.0);
    }
    for (int i = closed ? 0 : 1; i < (closed ? count : count - 1); ++i) {
        const std::array<Term, 3> secondDifference{{
            {(i + count - 1) % count, 1}, {i, -2}, {(i + 1) % count, 1}
        }};
        add(secondDifference, {0, 0}, kRegularization);
    }
    if (!closed) {
        for (int i : {0, count - 1}) {
            const Point anchor = i == 0 ? chain.front() : chain.back();
            for (int j = 0; j < count; ++j) {
                controls[j][0] -= normal[j * count + i] * anchor.x;
                controls[j][1] -= normal[j * count + i] * anchor.y;
                normal[j * count + i] = normal[i * count + j] = 0.0;
            }
            normal[i * count + i] = 1.0;
            controls[i] = {anchor.x, anchor.y};
        }
    }
    if (!solve(normal, controls)) return false;

    const auto evaluate = [&](int span, double t) {
        std::array<double, 2> point{};
        for (const auto& term : basis(span, t, count, closed)) {
            for (int d = 0; d < 2; ++d) point[d] += term.second * controls[term.first][d];
        }
        return point;
    };
    const auto start = evaluate(0, 0);
    Curve candidate{output.meters, output.confidence,
                    {static_cast<float>(start[0]), static_cast<float>(start[1])}, {}, true};
    for (int span = 0; span < spans; ++span) {
        // Express each knot interval as an equivalent cubic Bézier for rendering.
        const auto a = evaluate(span, 0);
        const auto b = evaluate(span, 1.0 / 3);
        const auto c = evaluate(span, 2.0 / 3);
        const auto d = evaluate(span, 1);
        Cubic piece{};
        for (int axis = 0; axis < 2; ++axis) {
            const double p = 27*b[axis] - 8*a[axis] - d[axis];
            const double q = 27*c[axis] - a[axis] - 8*d[axis];
            (axis == 0 ? piece.firstControl.x : piece.firstControl.y) = static_cast<float>((2*p-q)/18);
            (axis == 0 ? piece.secondControl.x : piece.secondControl.y) = static_cast<float>((2*q-p)/18);
        }
        piece.end = {static_cast<float>(d[0]), static_cast<float>(d[1])};
        const auto spanStart = candidate.pieces.empty() ? candidate.start : candidate.pieces.back().end;
        const int checks = std::max(8, static_cast<int>(std::ceil(2 * length / spans)));
        for (int i = 0; i <= checks; ++i) {
            const double t = static_cast<double>(i) / checks;
            const auto reference = arc.at((span + t) / spans);
            const auto fitted = cubicAt(spanStart, piece, t);
            if (!(std::hypot(reference.x - fitted.x, reference.y - fitted.y) <= kMaximumDisplacement)) {
                return false;
            }
        }
        candidate.pieces.push_back(piece);
    }
    output = std::move(candidate);
    return true;
}

}  // namespace isodepth
