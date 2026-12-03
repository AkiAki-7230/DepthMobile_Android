#include "IsodepthGeometry.h"
#include "IsodepthSpline.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <limits>

namespace isodepth {
namespace {

constexpr int kPatchSpan = 32;
constexpr int kMinimumChildSpan = 7;
constexpr float kMaxPlaneRelativeError = 0.065f;
constexpr float kMaxPatchDisplacement = 1.75f;
constexpr float kMaxJoinGap = 2.5f;
constexpr float kMinTangentAgreement = 0.65f;
constexpr float kEpsilon = 0.0005f;

struct Field {
    const float* data;
    int width;
    Region region;

    float at(int x, int y) const { return data[y * width + x]; }

    bool supports(Point p, float level) const {
        const int x = static_cast<int>(std::floor(p.x));
        const int y = static_cast<int>(std::floor(p.y));
        if (x < region.left || y < region.top || x >= region.right || y >= region.bottom) {
            return false;
        }
        const int nextX = std::min(x + 1, region.right - 1);
        const int nextY = std::min(y + 1, region.bottom - 1);
        const float dx = p.x - x;
        const float dy = p.y - y;
        const float values[] = {at(x, y), at(nextX, y), at(x, nextY), at(nextX, nextY)};
        const float weights[] = {(1 - dx) * (1 - dy), dx * (1 - dy), (1 - dx) * dy, dx * dy};
        const float tolerance = std::max(0.025f, level * 0.05f);
        float depth = 0.0f;
        for (int i = 0; i < 4; ++i) {
            if (weights[i] <= 1e-5f) continue;
            const float value = values[i];
            if (!std::isfinite(value) || value <= 0.0f ||
                std::abs(value - level) > 3.0f * tolerance) return false;
            depth += weights[i] * value;
        }
        return std::abs(depth - level) <= tolerance;
    }
};

struct Plane {
    float a;
    float b;
    float c;
    float confidence;
    float displacement;
};

struct Segment {
    Point ends[2];
    Region patch;  // Inclusive bounds shared with adjacent patches.
    float confidence;
};

Point interpolate(Point a, Point b, float t) {
    return {a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t};
}

float distance(Point a, Point b) { return std::hypot(a.x - b.x, a.y - b.y); }

bool fitPlane(const Field& field, Region box, Plane& plane) {
    // The regular sample grid is symmetric, so its centered x and y columns
    // are orthogonal. The three least-squares coefficients can be solved directly.
    const int stepX = (box.right - box.left) % 2 == 0 ? 2 : 1;
    const int stepY = (box.bottom - box.top) % 2 == 0 ? 2 : 1;
    const double centerX = (box.left + box.right) * 0.5;
    const double centerY = (box.top + box.bottom) * 0.5;
    double sum = 0.0, xSum = 0.0, ySum = 0.0, xx = 0.0, yy = 0.0;
    int count = 0;
    for (int y = box.top; y <= box.bottom; y += stepY) {
        for (int x = box.left; x <= box.right; x += stepX) {
            const float depth = field.at(x, y);
            if (!std::isfinite(depth) || depth <= 0.0f) return false;
            const double inverse = 1.0 / depth;
            const double px = x - centerX;
            const double py = y - centerY;
            sum += inverse;
            xSum += px * inverse;
            ySum += py * inverse;
            xx += px * px;
            yy += py * py;
            ++count;
        }
    }
    const double a = xSum / xx;
    const double b = ySum / yy;
    const double c = sum / count - a * centerX - b * centerY;
    double squaredError = 0.0;
    double maximumInverseError = 0.0;
    for (int y = box.top; y <= box.bottom; y += stepY) {
        for (int x = box.left; x <= box.right; x += stepX) {
            const double depth = field.at(x, y);
            const double error = (a * x + b * y + c) * depth - 1.0;
            if (std::abs(error) > kMaxPlaneRelativeError) return false;
            squaredError += error * error;
            maximumInverseError = std::max(maximumInverseError, std::abs(error) / depth);
        }
    }
    const float confidence = 1.0f - static_cast<float>(std::sqrt(squaredError / count)) /
            kMaxPlaneRelativeError;
    const double displacement = maximumInverseError / std::max(std::hypot(a, b), 1e-7);
    plane = {static_cast<float>(a), static_cast<float>(b), static_cast<float>(c),
             confidence, static_cast<float>(displacement)};
    return std::isfinite(plane.a) && std::isfinite(plane.b) && std::isfinite(plane.c);
}

bool makeSegment(const Field& field, Region box, const Plane& plane, float level, Segment& segment) {
    // Intersect a*x + b*y + c = 1/level with the patch rectangle analytically.
    const float constant = 1.0f / level - plane.c;
    const float gradient = std::hypot(plane.a, plane.b);
    if (gradient < 1e-7f) return false;  // Constant-depth patches have no unique contour.
    const float a = plane.a / gradient;
    const float b = plane.b / gradient;
    const float offset = constant / gradient;
    std::array<Point, 4> intersections{};
    int count = 0;
    const auto add = [&](float x, float y) {
        if (x < box.left - kEpsilon || x > box.right + kEpsilon ||
            y < box.top - kEpsilon || y > box.bottom + kEpsilon) return;
        const Point p{std::max<float>(box.left, std::min<float>(box.right, x)),
                      std::max<float>(box.top, std::min<float>(box.bottom, y))};
        for (int i = 0; i < count; ++i) {
            if (distance(p, intersections[i]) <= kEpsilon) return;
        }
        intersections[count++] = p;
    };
    if (std::abs(b) > 1e-7f) {
        add(box.left, (offset - a * box.left) / b);
        add(box.right, (offset - a * box.right) / b);
    }
    if (std::abs(a) > 1e-7f) {
        add((offset - b * box.top) / a, box.top);
        add((offset - b * box.bottom) / a, box.bottom);
    }
    if (count != 2) return false;
    const Point start = intersections[0];
    const Point end = intersections[1];
    // A line exactly on a shared seam is emitted only by the patch whose
    // left or top edge owns it. Keep contours on the exterior boundary.
    if ((box.right < field.region.right - 1 && std::abs(start.x - box.right) <= kEpsilon &&
         std::abs(end.x - box.right) <= kEpsilon) ||
        (box.bottom < field.region.bottom - 1 && std::abs(start.y - box.bottom) <= kEpsilon &&
         std::abs(end.y - box.bottom) <= kEpsilon)) return false;
    const float length = distance(start, end);
    if (length < 0.1f) return false;
    const int steps = std::max(1, static_cast<int>(std::ceil(length)));
    for (int i = 0; i <= steps; ++i) {
        if (!field.supports(interpolate(start, end, static_cast<float>(i) / steps), level)) return false;
    }
    segment = {{start, end}, box, plane.confidence};
    return true;
}

void collectSegments(const Field& field, Region box, const std::vector<float>& levels,
                     std::vector<std::vector<Segment>>& segments) {
    const bool splitX = box.right - box.left >= 2 * kMinimumChildSpan;
    const bool splitY = box.bottom - box.top >= 2 * kMinimumChildSpan;
    Plane plane{};
    if (fitPlane(field, box, plane) &&
        ((!splitX && !splitY) || plane.displacement <= kMaxPatchDisplacement)) {
        for (std::size_t i = 0; i < levels.size(); ++i) {
            Segment segment{};
            if (makeSegment(field, box, plane, levels[i], segment)) segments[i].push_back(segment);
        }
        return;
    }
    if (!splitX && !splitY) return;
    const int xs[] = {box.left, splitX ? (box.left + box.right) / 2 : box.right, box.right};
    const int ys[] = {box.top, splitY ? (box.top + box.bottom) / 2 : box.bottom, box.bottom};
    for (int j = 0; j < (splitY ? 2 : 1); ++j) {
        for (int i = 0; i < (splitX ? 2 : 1); ++i) {
            collectSegments(field, {xs[i], ys[j], xs[i + 1], ys[j + 1]}, levels, segments);
        }
    }
}

std::vector<int> associate(const Field& field, const std::vector<Segment>& segments, float level) {
    // Index right/left and bottom/top endpoints by their shared seam. An endpoint
    // can have at most one mutual match, preserving branches and open boundaries.
    const int count = static_cast<int>(segments.size()) * 2;
    std::vector<std::vector<int>> vertical(field.region.right);
    std::vector<std::vector<int>> horizontal(field.region.bottom);
    std::vector<float> bestScore(count, std::numeric_limits<float>::infinity());
    std::vector<int> best(count, -1);
    const auto point = [&](int i) { return segments[i / 2].ends[i % 2]; };
    for (int i = 0; i < count; ++i) {
        const Point p = point(i);
        const Region box = segments[i / 2].patch;
        if (std::abs(p.x - box.right) <= kEpsilon) vertical[box.right].push_back(i);
        if (std::abs(p.y - box.bottom) <= kEpsilon) horizontal[box.bottom].push_back(i);
    }
    const auto compare = [&](int i, const std::vector<int>& candidates) {
        const Point p = point(i);
        const Point inward = point(i ^ 1);
        for (const int j : candidates) {
            if (i / 2 == j / 2) continue;
            const Point q = point(j);
            const float gap = distance(p, q);
            if (gap > kMaxJoinGap) continue;
            const Point otherInward = point(j ^ 1);
            const float agreement = -((inward.x - p.x) * (otherInward.x - q.x) +
                                      (inward.y - p.y) * (otherInward.y - q.y)) /
                    (distance(p, inward) * distance(q, otherInward));
            if (agreement < kMinTangentAgreement) continue;
            if (!field.supports(interpolate(p, q, 0.25f), level) ||
                !field.supports(interpolate(p, q, 0.50f), level) ||
                !field.supports(interpolate(p, q, 0.75f), level)) continue;
            const float confidence = std::min(segments[i / 2].confidence, segments[j / 2].confidence);
            const float score = gap + (1.0f - agreement) + 0.5f * (1.0f - confidence);
            if (score < bestScore[i]) { bestScore[i] = score; best[i] = j; }
            if (score < bestScore[j]) { bestScore[j] = score; best[j] = i; }
        }
    };
    for (int i = 0; i < count; ++i) {
        const Point p = point(i);
        const Region box = segments[i / 2].patch;
        if (std::abs(p.x - box.left) <= kEpsilon) compare(i, vertical[box.left]);
        if (std::abs(p.y - box.top) <= kEpsilon) compare(i, horizontal[box.top]);
    }
    std::vector<int> links(count, -1);
    for (int i = 0; i < count; ++i) {
        if (best[i] >= 0 && best[best[i]] == i) links[i] = best[i];
    }
    return links;
}

Curve buildCurve(const Field& field, float level, float confidence, const std::vector<Point>& points,
                 bool closed, Method method) {
    Curve curve{level, confidence, points.front(), {}};
    if (method == Method::Spline && fitSpline(points, closed, curve)) {
        Point current = curve.start;
        bool supported = true;
        for (const auto& piece : curve.pieces) {
            const float lengthBound = distance(current, piece.firstControl) +
                    distance(piece.firstControl, piece.secondControl) + distance(piece.secondControl, piece.end);
            const int samples = std::max(1, static_cast<int>(std::ceil(2 * lengthBound)));
            for (int i = 0; i <= samples && supported; ++i) {
                supported = field.supports(cubicAt(current, piece, static_cast<double>(i) / samples), level);
            }
            if (!supported) break;
            current = piece.end;
        }
        if (supported) return curve;
        curve = {level, confidence, points.front(), {}};
    }
    Point current = curve.start;
    for (const Point end : points) {
        if (distance(current, end) <= kEpsilon) continue;
        curve.pieces.push_back({interpolate(current, end, 1.0f / 3),
                                interpolate(current, end, 2.0f / 3), end});
        current = end;
    }
    return curve;
}

void buildCurves(const Field& field, const std::vector<Segment>& segments, float level,
                 std::vector<Curve>& curves, Method method) {
    if (segments.empty()) return;
    const auto links = method == Method::Segments
            ? std::vector<int>(segments.size() * 2, -1)
            : associate(field, segments, level);
    std::vector<bool> visited(segments.size(), false);
    for (const bool cycles : {false, true}) {
        for (int start = 0; start < static_cast<int>(links.size()); ++start) {
            if (visited[start / 2] || (!cycles && links[start] != -1)) continue;
            int entrance = start;
            float confidence = 1.0f;
            std::vector<Point> points;
            do {
                const Segment& segment = segments[entrance / 2];
                visited[entrance / 2] = true;
                confidence = std::min(confidence, segment.confidence);
                const Point first = segment.ends[entrance % 2];
                if (points.empty() || distance(points.back(), first) > kEpsilon) points.push_back(first);
                points.push_back(segment.ends[(entrance ^ 1) % 2]);
                entrance = links[entrance ^ 1];
            } while (entrance >= 0 && !visited[entrance / 2]);
            if (entrance == start && distance(points.back(), points.front()) > kEpsilon) {
                points.push_back(points.front());
            }
            curves.push_back(buildCurve(field, level, confidence, points, entrance == start, method));
        }
    }
}

}  // namespace

std::vector<Curve> reconstruct(const float* depth, int width, int height, Region region,
                               const std::vector<float>& levels, Method method) {
    if (depth == nullptr || region.left < 0 || region.top < 0 ||
        region.right > width || region.bottom > height ||
        region.right - region.left < 2 || region.bottom - region.top < 2) return {};
    for (const float level : levels) {
        if (!std::isfinite(level) || level <= 0.0f) return {};
    }
    const Field field{depth, width, region};
    std::vector<std::vector<Segment>> segments(levels.size());
    // Balanced sizes avoid producing a one-pixel sliver at the image boundary.
    const int widthSpan = region.right - 1 - region.left;
    const int heightSpan = region.bottom - 1 - region.top;
    const int columns = (widthSpan + kPatchSpan - 1) / kPatchSpan;
    const int rows = (heightSpan + kPatchSpan - 1) / kPatchSpan;
    for (int row = 0; row < rows; ++row) {
        for (int column = 0; column < columns; ++column) {
            collectSegments(field, {region.left + column * widthSpan / columns,
                                    region.top + row * heightSpan / rows,
                                    region.left + (column + 1) * widthSpan / columns,
                                    region.top + (row + 1) * heightSpan / rows}, levels, segments);
        }
    }
    std::vector<Curve> curves;
    for (std::size_t i = 0; i < levels.size(); ++i) buildCurves(field, segments[i], levels[i], curves, method);
    return curves;
}

}  // namespace isodepth
