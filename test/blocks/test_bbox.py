from server.blocks.bbox import BoundingBox

PAGE = BoundingBox(0, 0, 200, 100)


def test_normalize_gives_rounded_fractions():
    assert BoundingBox(10, 5, 100, 50).normalize(PAGE) == (0.05, 0.05, 0.5, 0.5)
    assert BoundingBox(1, 1, 2, 3).normalize(BoundingBox(0, 0, 3, 3)) == (0.3333, 0.3333, 0.6667, 1.0)


def test_normalize_clamps_to_the_page():
    assert BoundingBox(-10, -10, 300, 50).normalize(PAGE) == (0, 0, 1, 0.5)


def test_normalize_drops_boxes_with_nothing_left():
    assert BoundingBox(250, 0, 300, 50).normalize(PAGE) is None
    assert BoundingBox(50, 50, 10, 60).normalize(PAGE) is None
    assert BoundingBox(10, 10, 20, 20).normalize(BoundingBox(0, 0, 0, 100)) is None
