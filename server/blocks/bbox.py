from typing import NamedTuple


class BoundingBox(NamedTuple):
    """Box in a 2D container as (x1, y1, x2, y2), x2 > x1 and y2 > y1; ported from idp"""

    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    def relative(self, container: 'BoundingBox') -> 'BoundingBox':
        """This box as fractions of the container"""
        width, height = container.width, container.height
        return BoundingBox(
            (self.x1 - container.x1) / width,
            (self.y1 - container.y1) / height,
            (self.x2 - container.x1) / width,
            (self.y2 - container.y1) / height,
        )

    def normalize(self, container: 'BoundingBox') -> 'BoundingBox | None':
        """Fractions of the container clamped to its edges and rounded to 4 decimals

        None when a coordinate is missing, the container is empty or nothing of the box is left.
        """
        if None in self or None in container or container.width <= 0 or container.height <= 0:
            return None
        bbox = BoundingBox(*(round(min(max(value, 0), 1), 4) for value in self.relative(container)))
        return bbox if bbox.width > 0 and bbox.height > 0 else None
