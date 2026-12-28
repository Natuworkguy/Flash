"""Bounded, screen-relative line geometry for Computer Use annotations."""
import math

COLORS = {
    "orange": "#ff874f", "red": "#ff5252", "yellow": "#ffda44",
    "green": "#43df99", "blue": "#55aaff", "white": "#ffffff",
}
SHAPES = ("line", "arrow", "rectangle", "ellipse", "freehand")
MAX_POINTS = 64


def points_for(args: dict, size: tuple[int, int]) -> list[tuple[float, float]]:
    """Validate every point before any mark or mouse event is emitted."""
    width, height = size
    raw = args.get("points")
    if raw is None:
        raw = [{"x": args.get("x"), "y": args.get("y")},
               {"x": args.get("to_x"), "y": args.get("to_y")}]
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_POINTS:
        raise ValueError(f"Supply 2 to {MAX_POINTS} screenshot points.")
    points = []
    for point in raw:
        try:
            if not isinstance(point, dict):
                raise ValueError
            x, y = float(point["x"]), float(point["y"])
        except (TypeError, KeyError, ValueError, OverflowError):
            raise ValueError("Each point needs numeric x and y.") from None
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError("A point is outside the latest screenshot.")
        points.append((x, y))
    return points


def mark_for(args: dict, size: tuple[int, int]) -> dict:
    """Convert the requested shape to normalized, click-through ink."""
    points = points_for(args, size)
    shape = str(args.get("shape", "freehand")).lower()
    color = str(args.get("color", "orange")).lower()
    if shape not in SHAPES or color not in COLORS:
        raise ValueError("Choose a supported shape and color.")
    try:
        width = float(args.get("width", 4))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Width must be a number from 2 to 20.") from None
    if not 2 <= width <= 20:
        raise ValueError("Width must be a number from 2 to 20.")
    (x1, y1), (x2, y2) = points[0], points[-1]
    if shape != "freehand" and len(points) != 2:
        raise ValueError("This shape needs exactly two points.")
    if shape == "rectangle":
        points = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
    elif shape == "ellipse":
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        rx, ry = (x2 - x1) / 2, (y2 - y1) / 2
        points = [(cx + rx * math.cos(i * math.tau / 48),
                   cy + ry * math.sin(i * math.tau / 48))
                  for i in range(49)]
    elif shape == "arrow":
        angle = math.atan2(y2 - y1, x2 - x1)
        length = min(22, math.hypot(x2 - x1, y2 - y1) / 3)
        a = (x2 - length * math.cos(angle - .5),
             y2 - length * math.sin(angle - .5))
        b = (x2 - length * math.cos(angle + .5),
             y2 - length * math.sin(angle + .5))
        points = [(x1, y1), (x2, y2), a, (x2, y2), b]
    sw, sh = size
    return {"color": COLORS[color], "width": width / sw,
            "points": [[max(0, min(1, x / sw)), max(0, min(1, y / sh))]
                       for x, y in points]}
