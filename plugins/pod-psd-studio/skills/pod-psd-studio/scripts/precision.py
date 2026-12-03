"""Pixel-guided contour tracing and local matte refinement."""
import numpy as np


def follow_edge(score, anchors, radius=12):
    """Track a predominantly vertical image edge in a corridor around trusted anchors."""
    anchors = np.asarray(anchors, dtype=int)
    rows = np.arange(anchors[0, 0], anchors[-1, 0] + 1)
    expected = np.interp(rows, anchors[:, 0], anchors[:, 1])
    offsets = np.arange(-radius, radius + 1)
    columns = np.rint(expected).astype(int)[:, None] + offsets
    columns = np.clip(columns, 0, score.shape[1] - 1)
    reward = score[rows[:, None], columns] - .13 * np.abs(columns - expected[:, None])
    distances = np.abs(columns[1:, :, None] - columns[:-1, None, :])
    nominal_slope = np.abs(np.diff(expected))[:, None, None]
    transitions = .52 * (distances - nominal_slope)**2
    cumulative = reward[0]
    history = []
    for row, penalty in zip(reward[1:], transitions):
        candidates = cumulative[None, :] - penalty
        predecessor = candidates.argmax(axis=1)
        cumulative = row + np.max(candidates, axis=1)
        history.append(predecessor)
    chosen = [int(cumulative.argmax())]
    for predecessor in reversed(history):
        chosen.append(int(predecessor[chosen[-1]]))
    return columns[np.arange(len(rows)), chosen[::-1]].tolist()


def refine_alpha(rgb, trimap, steps=85):
    """Diffuse confidence along image colors while keeping foreground/background seeds fixed."""
    rgb = np.asarray(rgb, dtype=np.float32)
    seeds = np.asarray(trimap, dtype=np.uint8)
    estimate = seeds.astype(np.float32) / 255
    unknown = (seeds > 0) & (seeds < 255)
    if not unknown.any():
        return seeds.copy()
    padded = np.pad(rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
    adjacent = ((np.s_[:-2, 1:-1], 1), (np.s_[2:, 1:-1], 1),
                (np.s_[1:-1, :-2], 1), (np.s_[1:-1, 2:], 1))
    weights = []
    for area, distance in adjacent:
        difference = np.mean((padded[area] - rgb)**2, axis=2)
        weights.append(np.maximum(np.exp(-difference / 110) / distance, 1e-7))
    total = np.sum(weights, axis=0)
    for _ in range(steps):
        padded_alpha = np.pad(estimate, 1, mode="edge")
        averaged = sum(w * padded_alpha[area] for (area, _), w in zip(adjacent, weights)) / total
        estimate[unknown] = averaged[unknown]
    return np.uint8(np.rint(np.clip(estimate, 0, 1) * 255))


def mapping_distortion(first, second, edge):
    """Describe source-scale and direction changes across an aligned shared edge."""
    start, end = np.asarray(edge, dtype=float)
    ux, uy = end - start
    normal = np.array([-uy, ux]) / np.hypot(ux, uy)
    points = np.linspace(start, end, 17)
    offset = normal * 1e-5
    axes = [(mapping.project(points+offset) - mapping.project(points-offset)) / 2
            for mapping in (first, second)]
    lengths = [np.linalg.norm(axis, axis=1) for axis in axes]
    cos = np.sum(axes[0]*axes[1], axis=1) / np.maximum(lengths[0]*lengths[1], 1e-12)
    ratios = lengths[1] / np.maximum(lengths[0], 1e-12)
    return {"max_angle_change_deg": float(np.degrees(np.arccos(np.clip(cos, -1, 1))).max()),
            "max_scale_ratio": float(np.maximum(ratios, 1 / np.maximum(ratios, 1e-12)).max()),
            "scale_balance": float(np.sqrt(ratios.min() * ratios.max()))}


def rebalance_levels(levels, scale_ratios):
    """Redistribute provisional source-band widths while keeping outside endpoints fixed."""
    levels = np.asarray(levels, dtype=float)
    sizes = np.diff(levels) * np.cumprod([1, *scale_ratios])
    return np.r_[levels[0], levels[0] + np.cumsum(sizes / sizes.sum()) * (levels[-1]-levels[0])]
