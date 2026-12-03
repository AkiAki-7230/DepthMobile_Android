#include "IsodepthGeometry.h"

#include <chrono>
#include <cstddef>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>

namespace {

float parseNumber(const std::string& text) {
    std::size_t end = 0;
    const float value = std::stof(text, &end);
    if (end != text.size()) throw std::runtime_error("Invalid number: " + text);
    return value;
}

void writeJson(std::ostream& out, int width, int height, const std::vector<isodepth::Curve>& curves,
               const std::vector<double>& milliseconds) {
    const auto point = [&](isodepth::Point p) { out << '[' << p.x << ',' << p.y << ']'; };
    out << "{\"width\":" << width << ",\"height\":" << height << ",\"reconstruct_ms\":[";
    for (std::size_t i = 0; i < milliseconds.size(); ++i) out << (i ? "," : "") << milliseconds[i];
    out << "],\"curves\":[";
    for (std::size_t i = 0; i < curves.size(); ++i) {
        const auto& curve = curves[i];
        out << (i == 0 ? "\n" : ",\n") << "{\"meters\":" << curve.meters
            << ",\"confidence\":" << curve.confidence
            << ",\"spline\":" << (curve.spline ? "true" : "false") << ",\"start\":";
        point(curve.start);
        out << ",\"pieces\":[";
        for (std::size_t j = 0; j < curve.pieces.size(); ++j) {
            if (j != 0) out << ',';
            out << "{\"first_control\":";
            point(curve.pieces[j].firstControl);
            out << ",\"second_control\":";
            point(curve.pieces[j].secondControl);
            out << ",\"end\":";
            point(curve.pieces[j].end);
            out << '}';
        }
        out << "]}";
    }
    out << "\n]}\n";
}

void writeSvg(std::ostream& out, int width, int height, const std::vector<isodepth::Curve>& curves) {
    out << "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"-0.5 -0.5 " << width << ' '
        << height << "\">\n<g fill=\"none\" stroke=\"#2563eb\" stroke-width=\"1\">\n";
    for (const auto& curve : curves) {
        out << "<path data-meters=\"" << curve.meters << "\" data-confidence=\"" << curve.confidence
            << "\" d=\"M " << curve.start.x << ' ' << curve.start.y;
        for (const auto& piece : curve.pieces) {
            out << " C " << piece.firstControl.x << ' ' << piece.firstControl.y << ' '
                << piece.secondControl.x << ' ' << piece.secondControl.y << ' '
                << piece.end.x << ' ' << piece.end.y;
        }
        out << "\"/>\n";
    }
    out << "</g>\n</svg>\n";
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::cerr << "Usage: isodepth_export depth.txt output_prefix meters [meters...] "
                     "[--method=segments|linked|spline] [--repeat=N]\n";
        return 2;
    }
    try {
        std::ifstream input(argv[1]);
        int width = 0, height = 0;
        if (!(input >> width >> height) || width < 2 || height < 2 ||
            width > 4096 || height > 4096) {
            throw std::runtime_error("Expected width and height in [2, 4096]");
        }
        std::vector<float> depth(static_cast<std::size_t>(width) * height);
        std::string cell;
        for (float& value : depth) {
            if (!(input >> cell)) throw std::runtime_error("Depth grid has too few values");
            value = parseNumber(cell);
        }
        if (input >> cell) throw std::runtime_error("Depth grid has extra values");
        std::vector<float> levels;
        auto method = isodepth::Method::Spline;
        int repeats = 1;
        for (int i = 3; i < argc; ++i) {
            const std::string argument(argv[i]);
            if (argument.rfind("--method=", 0) == 0) {
                const auto name = argument.substr(9);
                if (name == "segments") method = isodepth::Method::Segments;
                else if (name == "linked") method = isodepth::Method::Linked;
                else if (name == "spline") method = isodepth::Method::Spline;
                else throw std::runtime_error("Unknown reconstruction method: " + name);
                continue;
            }
            if (argument.rfind("--repeat=", 0) == 0) {
                const float requested = parseNumber(argument.substr(9));
                if (!(requested >= 1 && requested <= 1000) ||
                    requested != static_cast<int>(requested)) {
                    throw std::runtime_error("Expected a repeat count in [1, 1000]");
                }
                repeats = static_cast<int>(requested);
                continue;
            }
            const float level = parseNumber(argument);
            if (!(level > 0.0f && level <= 10000.0f)) {
                throw std::runtime_error("Expected a positive finite depth level");
            }
            levels.push_back(level);
        }
        if (levels.empty()) throw std::runtime_error("At least one depth level is required");
        std::vector<isodepth::Curve> curves;
        std::vector<double> milliseconds;
        for (int i = 0; i < repeats; ++i) {
            const auto started = std::chrono::steady_clock::now();
            curves = isodepth::reconstruct(depth.data(), width, height, {0, 0, width, height}, levels, method);
            const auto elapsed = std::chrono::steady_clock::now() - started;
            milliseconds.push_back(std::chrono::duration<double, std::milli>(elapsed).count());
        }
        const std::string prefix(argv[2]);
        std::ofstream json(prefix + ".json");
        std::ofstream svg(prefix + ".svg");
        if (!json || !svg) throw std::runtime_error("Could not open output files");
        json << std::setprecision(8);
        svg << std::setprecision(8);
        writeJson(json, width, height, curves, milliseconds);
        writeSvg(svg, width, height, curves);
        json.close();
        svg.close();
        if (!json || !svg) throw std::runtime_error("Could not write output files");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
    return 0;
}
