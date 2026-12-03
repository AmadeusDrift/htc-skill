"""Image-space masks and print-source mappings."""
import numpy as np
from PIL import Image, ImageChops, ImageDraw

UNIT_QUAD = [[0, 0], [1, 0], [1, 1], [0, 1]]


class Mapping:
    def __init__(self, source, target):
        self.source = np.asarray(source, dtype=float)
        self.target = np.asarray(target, dtype=float)
        if self.source.shape != (4, 2) or self.target.shape != (4, 2):
            raise ValueError("A mapping needs four source and four target corners")
        if not np.isfinite(self.source).all() or not np.isfinite(self.target).all():
            raise ValueError("Mapping coordinates must be finite")
        self._check_quad(self.source)
        self._check_quad(self.target)
        equations = []
        for (u, v), (x, y) in zip(self.source, self.target):
            equations.extend([[u, v, 1, 0, 0, 0, -x*u, -x*v],
                              [0, 0, 0, u, v, 1, -y*u, -y*v]])
        try:
            params = np.linalg.solve(equations, self.target.ravel())
        except np.linalg.LinAlgError as error:
            raise ValueError("Degenerate mapping coordinates") from error
        self.matrix = np.append(params, 1).reshape((3, 3))

    @staticmethod
    def _check_quad(points):
        side = np.roll(points, -1, axis=0) - points
        next_side = np.roll(side, -1, axis=0)
        turns = side[:, 0] * next_side[:, 1] - side[:, 1] * next_side[:, 0]
        if not (np.all(turns > 1e-9) or np.all(turns < -1e-9)):
            raise ValueError("Mapping quad must be convex and in perimeter order")

    def project(self, points):
        points = np.asarray(points, dtype=float)
        projected = np.column_stack((points, np.ones(len(points)))) @ self.matrix.T
        if np.any(np.abs(projected[:, 2]) < 1e-9):
            raise ValueError("Perspective is singular at a requested point")
        return projected[:, :2] / projected[:, 2, None]

    def full_quad(self):
        depth = np.column_stack((UNIT_QUAD, np.ones(4))) @ self.matrix[2]
        if np.min(depth) <= 0 <= np.max(depth):
            raise ValueError("Perspective crosses a vanishing line within the source canvas")
        return self.project(UNIT_QUAD).ravel().tolist()


def seam_error(first, second, edge):
    points = np.linspace(*np.asarray(edge, dtype=float), 65)
    distances = np.linalg.norm(first.project(points) - second.project(points), axis=1)
    return float(distances.max())


def match_edge(anchor, change, edge):
    start, end = np.asarray(edge, dtype=float)
    span = end - start
    if np.linalg.norm(span) < 1e-9:
        raise ValueError("Fold edge endpoints must differ")
    for mapping in (anchor, change):
        indices = []
        for point in (start, end):
            distance = np.linalg.norm(mapping.source - point, axis=1)
            index = int(np.argmin(distance))
            if distance[index] > 1e-8:
                raise ValueError("Fold edge endpoints must be corners of both source faces")
            indices.append(index)
        if (indices[1] - indices[0]) % 4 not in (1, 3):
            raise ValueError("Fold edge must join adjacent source corners")
    if np.max(np.abs(anchor.project([start, end]) - change.project([start, end]))) > 0.25:
        raise ValueError("Fold endpoints do not match in image space")
    frame = np.array([[span[0], -span[1], start[0]],
                      [span[1], span[0], start[1]], [0, 0, 1]])
    inv_frame = np.linalg.inv(frame)
    preserved = anchor.matrix @ frame
    local = np.column_stack((change.source, np.ones(4))) @ inv_frame.T
    equations, output = [], []
    for (along, across, _), (x, y) in zip(local, change.target):
        if abs(across) < 1e-8:
            continue
        fixed = preserved[:, 0] * along + preserved[:, 2]
        equations.extend([[across, 0, -x*across], [0, across, -y*across]])
        output.extend([x*fixed[2] - fixed[0], y*fixed[2] - fixed[1]])
    if len(equations) < 4:
        raise ValueError("Fold edge must be a boundary of both source faces")
    preserved[:, 1] = np.linalg.lstsq(equations, output, rcond=None)[0]
    change.matrix = preserved @ inv_frame
    Mapping._check_quad(change.project(change.source))
    return change


def polygon_mask(size, polygons):
    scale = 3
    canvas = Image.new("L", (size[0] * scale, size[1] * scale))
    draw = ImageDraw.Draw(canvas)
    for polygon in polygons:
        if len(polygon) < 3:
            raise ValueError("A mask polygon requires at least three points")
        draw.polygon([(round(x*scale), round(y*scale)) for x, y in polygon], fill=255)
    return canvas.resize(size, Image.Resampling.LANCZOS)


def effective_mask(product, printable, protected, face):
    safe = ImageChops.invert(protected)
    visible = ImageChops.darker(ImageChops.darker(product, printable), face)
    return ImageChops.multiply(visible, safe)


def visible_faces(masks, depths):
    """Create exclusive pixel ownership only where individually declared faces meet."""
    taken = Image.new("L", masks[0].size)
    result = [None] * len(masks)
    for index in sorted(range(len(masks)), key=lambda i: depths[i], reverse=True):
        cells = masks[index].point(lambda value: 255 if value >= 128 else 0)
        result[index] = ImageChops.subtract(cells, taken)
        taken = ImageChops.lighter(taken, cells)
    return result
