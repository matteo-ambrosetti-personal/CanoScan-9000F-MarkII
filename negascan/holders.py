"""Film format presets.

Frame sizes are given as they sit in the 9000F Mark II film holders: the
strips run along the long (y) axis of the platen, so a 35mm frame is
24mm wide and 36mm tall in scan coordinates. The planner lets the user
swap width and height for any strip.
"""
from __future__ import annotations

HOLDERS = [
    {
        "id": "35mm",
        "name": "35mm film strips",
        "film_type": "color_negative",
        "frame_w": 24.0,
        "frame_h": 36.0,
        "pitch": 38.0,
        "default_count": 6,
        "default_dpi": 2400,
    },
    {
        "id": "120-645",
        "name": "120 film, 6x4.5",
        "film_type": "color_negative",
        "frame_w": 56.0,
        "frame_h": 41.5,
        "pitch": 44.0,
        "default_count": 4,
        "default_dpi": 1600,
    },
    {
        "id": "120-66",
        "name": "120 film, 6x6",
        "film_type": "color_negative",
        "frame_w": 56.0,
        "frame_h": 56.0,
        "pitch": 60.0,
        "default_count": 3,
        "default_dpi": 1600,
    },
    {
        "id": "120-67",
        "name": "120 film, 6x7",
        "film_type": "color_negative",
        "frame_w": 56.0,
        "frame_h": 69.5,
        "pitch": 74.0,
        "default_count": 3,
        "default_dpi": 1200,
    },
    {
        "id": "120-69",
        "name": "120 film, 6x9",
        "film_type": "color_negative",
        "frame_w": 56.0,
        "frame_h": 84.0,
        "pitch": 88.0,
        "default_count": 2,
        "default_dpi": 1200,
    },
    {
        "id": "slides",
        "name": "35mm mounted slides",
        "film_type": "slide",
        "frame_w": 24.0,
        "frame_h": 36.0,
        "pitch": 52.0,
        "default_count": 4,
        "default_dpi": 2400,
    },
]


def get_holder(holder_id: str) -> dict:
    for h in HOLDERS:
        if h["id"] == holder_id:
            return h
    raise KeyError(holder_id)
