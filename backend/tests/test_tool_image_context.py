"""Regression tests for tool source image context reconstruction."""

import math

from PIL import Image

import app.api.routes as routes
from app.models.schemas import Point, Polygon, Session, Tool
from app.services.session_store import SessionStore


def _rotate_points(points: list[Point], angle_deg: float) -> list[Point]:
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return [
        Point(x=p.x * cos_a - p.y * sin_a, y=p.x * sin_a + p.y * cos_a)
        for p in points
    ]


def _apply_affine(transform: list[float], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = transform
    return a * x + c * y + e, b * x + d * y + f


def test_tool_image_context_reconstructs_rotated_transform(tmp_path, monkeypatch):
    monkeypatch.setattr(routes.settings, "storage_path", tmp_path)

    user_path = tmp_path / "default"
    processed = user_path / "processed"
    processed.mkdir(parents=True)

    corrected_path = processed / "sample.png"
    Image.new("RGB", (640, 480), "white").save(corrected_path)

    polygon = Polygon(
        id="poly-1",
        label="tool",
        points=[
            Point(x=100, y=120),
            Point(x=260, y=110),
            Point(x=280, y=170),
            Point(x=140, y=210),
        ],
    )
    scale_factor = 0.5
    centered, _, _ = routes.polygon_scaler.scale_and_centre(polygon, scale_factor)
    rotated_points = _rotate_points(centered, 37.0)

    tool = Tool(
        id="tool-1",
        name="tool",
        points=rotated_points,
        source_session_id="session-1",
        source_polygon_id=polygon.id,
        source_image_transform=None,
    )

    sessions = SessionStore(user_path)
    sessions.set(
        "session-1",
        Session(
            id="session-1",
            corrected_image_path="default/processed/sample.png",
            scale_factor=scale_factor,
            polygons=[polygon],
        ),
    )

    image_context, updated = routes._tool_image_context(tool, sessions)

    assert updated is True
    assert image_context is not None
    assert tool.source_image_path == "default/processed/sample.png"
    assert tool.source_image_width == 640
    assert tool.source_image_height == 480

    transform = image_context["transform"]
    assert abs(transform[1]) > 1e-3
    assert abs(transform[2]) > 1e-3

    for src_point, expected in zip(polygon.points, rotated_points):
        mapped_x, mapped_y = _apply_affine(transform, src_point.x, src_point.y)
        assert math.isclose(mapped_x, expected.x, abs_tol=1e-6)
        assert math.isclose(mapped_y, expected.y, abs_tol=1e-6)