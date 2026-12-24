"""TU/e Canvas authentication, REST client, idempotent indexing, and course sync."""

from .auth import get_canvas_cookie_header, validate_cookie_header
from .client import CanvasClient
from .sync import CourseTarget, discover_courses, init_courses, scrape_course, sync_courses

__all__ = [
    "CanvasClient",
    "CourseTarget",
    "discover_courses",
    "get_canvas_cookie_header",
    "init_courses",
    "scrape_course",
    "sync_courses",
    "validate_cookie_header",
]
