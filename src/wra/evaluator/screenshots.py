import io
import logging
import math
from collections.abc import Callable

from ollama import ResponseError

logger = logging.getLogger(__name__)

PIXELS_PER_IMAGE_TOKEN = 1024
MIN_SCREENSHOT_PIXELS = 1_000_000
MAX_IMAGE_SHRINKS = 3
IMAGE_BUDGET_STATUS = 413


def fit_screenshots(paths: list[str], max_pixels: int | None) -> list[str | bytes]:
    if max_pixels is None:
        return paths
    from PIL import Image

    with_sizes = []
    for path in paths:
        with Image.open(path) as image:
            with_sizes.append((path, image.size))
    total = sum(width * height for _, (width, height) in with_sizes)
    if total <= max_pixels:
        return paths
    scale = math.sqrt(max_pixels / total)
    fitted: list[str | bytes] = []
    scaled_total = 0
    for path, (width, height) in with_sizes:
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        scaled_total += size[0] * size[1]
        with Image.open(path) as image:
            buffer = io.BytesIO()
            image.resize(size, Image.LANCZOS).save(buffer, format="PNG")
        fitted.append(buffer.getvalue())
    logger.info("Evaluation screenshots downscaled: pixels=%d->%d scale=%.3f", total, scaled_total, scale)
    return fitted


def is_image_budget_error(exc: BaseException) -> bool:
    return isinstance(exc, ResponseError) and exc.status_code == IMAGE_BUDGET_STATUS


def generate_with_image_shrink(
    generate: Callable[[list[str | bytes]], str],
    paths: list[str],
    images: list[str | bytes],
    max_pixels: int | None,
    label: str,
) -> tuple[str, list[str | bytes]]:
    budget = max_pixels
    for shrinks in range(MAX_IMAGE_SHRINKS + 1):
        try:
            return generate(images), images
        except ResponseError as exc:
            if not is_image_budget_error(exc) or shrinks == MAX_IMAGE_SHRINKS:
                raise
            current = screenshot_pixels(paths) if budget is None else min(budget, screenshot_pixels(paths))
            if current <= MIN_SCREENSHOT_PIXELS:
                raise
            budget = max(MIN_SCREENSHOT_PIXELS, current // 2)
            logger.warning("%s rejected the screenshots as too large, retrying with a smaller budget: pixels=%d->%d (%s)", label, current, budget, exc)
            images = fit_screenshots(paths, budget)
    raise AssertionError("unreachable")


def screenshot_pixels(paths: list[str]) -> int:
    from PIL import Image

    total = 0
    for path in paths:
        with Image.open(path) as image:
            total += image.width * image.height
    return total
