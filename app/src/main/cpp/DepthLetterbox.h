#pragma once

#include "IsodepthGeometry.h"

#include <algorithm>
#include <cmath>

inline isodepth::Region depthLetterboxRegion(int sourceWidth, int sourceHeight,
                                             int modelWidth, int modelHeight) {
    const float scale = std::min(static_cast<float>(modelWidth) / sourceWidth,
                                 static_cast<float>(modelHeight) / sourceHeight);
    const int width = std::max(1, std::min(modelWidth, static_cast<int>(std::round(sourceWidth * scale))));
    const int height = std::max(1, std::min(modelHeight, static_cast<int>(std::round(sourceHeight * scale))));
    const int left = (modelWidth - width) / 2;
    const int top = (modelHeight - height) / 2;
    return {left, top, left + width, top + height};
}
