"""Compare matching rules on two inverse-depth planes sharing a vertical seam."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import numpy as np


LEVELS = (2.0, 3.0, 5.0)
SPAN = 16
HALF_HEIGHT = 8
MAX_GAP_PX = 4.0
VARIANCE_FLOOR_PX2 = 0.25


def fit_endpoint(depth, x, y, level):
    # Keep the overlap at x=0 in the input for both fits. Their errors can correlate.
    design = np.column_stack((x.ravel(), y.ravel(), np.ones(x.size)))
    inverse = 1.0 / depth.ravel()
    coefficients, _, _, _ = np.linalg.lstsq(design, inverse, rcond=None)
    residual = inverse - design @ coefficients
    if np.max(np.abs(residual * depth.ravel())) > 0.065:
        return None
    a, b, c = coefficients
    if abs(b) < 1e-7:
        return None
    seam_y = (1 / level - c) / b
    if abs(seam_y) > HALF_HEIGHT:
        return None
    variance = residual @ residual / (len(inverse) - 3)
    covariance = variance * np.linalg.inv(design.T @ design)
    jacobian = -np.array([0.0, seam_y, 1.0]) / b
    return seam_y, float(jacobian @ covariance @ jacobian), np.array([b, -a]) * np.sign(b)


def seam_support(depth, first_y, second_y, level):
    positions = np.linspace(first_y, second_y, 5)[1:-1] + HALF_HEIGHT
    lower = np.floor(positions).astype(int)
    upper = np.ceil(positions).astype(int)
    tolerance = max(0.025, level * 0.05)
    fraction = positions - lower
    observed = depth[lower] * (1 - fraction) + depth[upper] * fraction
    nearby = np.column_stack((depth[lower], depth[upper]))
    return bool(np.all(np.abs(nearby - level) <= 3 * tolerance) and
                np.all(np.abs(observed - level) <= tolerance))


def evaluate_pair(left, right, seam, level, left_grid, right_grid):
    first = fit_endpoint(left, *left_grid, level)
    second = fit_endpoint(right, *right_grid, level)
    results = dict.fromkeys(("fixed_gap", "wider_gap", "uncertainty"), False)
    if first is None or second is None:
        return results, None
    first_y, first_variance, first_tangent = first
    second_y, second_variance, second_tangent = second
    gap = abs(first_y - second_y)
    agreement = (first_tangent @ second_tangent /
                 (np.linalg.norm(first_tangent) * np.linalg.norm(second_tangent)))
    if agreement < 0.65 or not seam_support(seam, first_y, second_y, level):
        return results, None
    # The independence approximation is tested here, not treated as calibration.
    variance = first_variance + second_variance + VARIANCE_FLOOR_PX2
    normalized_gap = gap * gap / variance
    results["fixed_gap"] = bool(gap <= 2.5)
    results["wider_gap"] = bool(gap <= MAX_GAP_PX)
    results["uncertainty"] = bool(gap <= MAX_GAP_PX and normalized_gap <= 3.84)
    return results, normalized_gap


def run(trials, seed):
    rng = np.random.default_rng(seed)
    y = np.arange(-HALF_HEIGHT, HALF_HEIGHT + 1)
    x = np.arange(-SPAN, SPAN + 1)
    xx, yy = np.meshgrid(x, y)
    left_grid = xx[:, :SPAN+1], yy[:, :SPAN+1]
    right_grid = xx[:, SPAN:], yy[:, SPAN:]
    rows = []
    for level in LEVELS:
        for noise in (0.001, 0.004, 0.008):
            counts = defaultdict(lambda: dict(tp=0, fp=0, tn=0, fn=0))
            positive_distances = []
            for joins in (True, False):
                for _ in range(trials):
                    slope = rng.uniform(0.00012, 0.0012) * (3 / level)
                    crossing = rng.uniform(-2, 2)
                    jump = 0 if joins else rng.uniform(1, 5)
                    inverse = 1 / level + slope * (yy - crossing -
                                                    np.where(xx > 0, jump, 0)) + slope * 0.1 * xx
                    # A patch-correlated offset models smooth prediction error, which
                    # residual-based variance may miss. Positive and negative trials share it.
                    bias = rng.normal(0, noise * 0.35 / level, size=2)
                    observed = inverse + np.where(xx <= 0, bias[0], bias[1])
                    observed += rng.normal(0, noise / level, size=xx.shape)
                    depth = 1 / observed
                    results, z2 = evaluate_pair(depth[:, :SPAN+1], depth[:, SPAN:],
                                                depth[:, SPAN], level, left_grid, right_grid)
                    for method, accepted in results.items():
                        counts[method][("tp" if accepted else "fn") if joins else
                                       ("fp" if accepted else "tn")] += 1
                    if joins and z2 is not None:
                        positive_distances.append(z2)
            rows.append(dict(level_m=level, relative_noise=noise, methods=dict(counts),
                             positive_support_pairs=len(positive_distances),
                             positive_nominal_coverage=(float(np.mean(np.asarray(positive_distances) <= 3.84))
                                                        if positive_distances else None)))
    return {"seed": seed, "trials_per_truth_class": trials, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=200)
    parser.add_argument("--seed", type=int, default=2027)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    report = run(args.trials, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
