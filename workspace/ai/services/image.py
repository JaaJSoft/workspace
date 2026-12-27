"""Standalone AI image generation/editing service used by chat tools and REST endpoints."""

import base64
import binascii
import io
import logging
import math
import time

from django.conf import settings

from workspace.common.logging import scrub

from ..client import get_image_client, is_openai

logger = logging.getLogger(__name__)

VALID_SIZES = ("1024x1024", "1792x1024", "1024x1792")
DEFAULT_SIZE = "1024x1024"
# The largest picture a caller may hand an edit in place of the stored one.
MAX_EDIT_SOURCE_BYTES = 20 * 1024 * 1024

# Sub-500 statuses a later call can still clear: request timeout, conflict,
# too early, rate limit. Anything else below 500 is a rejection that would
# repeat identically (bad prompt, bad key, unknown model).
RETRYABLE_STATUSES = frozenset({408, 409, 425, 429})

# What a backend answers on an endpoint it does not have.
NO_ENDPOINT_STATUSES = frozenset({404, 405, 501})


class ImageGenerationError(RuntimeError):
    """The image backend did not return an image.

    *attempts* is how many calls were made before giving up: a rejected
    prompt stops at one, a flaky backend burns the whole budget.

    *rejected* says the backend passed a verdict on the request itself
    rather than falling over. It is the difference between the two pieces
    of advice worth giving a model: rewrite the prompt, or stop trying and
    tell the user the service is down.

    *status* is the HTTP status of that verdict, None without one: a 400 is
    about the prompt, a 401 or a 404 about how the server is set up.
    """

    def __init__(self, message, attempts=1, rejected=False, status=None):
        super().__init__(message)
        self.attempts = attempts
        self.rejected = rejected
        self.status = status


def ai_generate_image(prompt: str, size: str = DEFAULT_SIZE) -> bytes:
    """Generate an image from a text description.

    Args:
        prompt: Text description of the image to create.
        size: Output size. Must be one of VALID_SIZES; defaults to
              '1024x1024' if an invalid value is given.

    Returns:
        Raw bytes of the generated image.

    Raises:
        ValueError: If *prompt* is empty or AI is not configured.
        ImageGenerationError: If every attempt failed.
    """
    if not prompt or not prompt.strip():
        raise ValueError("prompt is required")

    client = get_image_client()
    if not client:
        raise ValueError("AI is not configured")

    size = normalize_size(size)

    logger.info(
        "Starting image generation: model=%s size=%s prompt=%.80s",
        settings.AI_IMAGE_MODEL,
        size,
        scrub(prompt),
    )

    def attempt():
        response = client.images.generate(
            model=settings.AI_IMAGE_MODEL,
            prompt=prompt,
            size=size,
            n=1,
            response_format="b64_json",
        )
        return _decode_first_image(response)

    image_data = _run_with_retry(attempt, "generate", prompt)

    logger.info(
        "Image generated: model=%s size=%s bytes=%d prompt=%.80s",
        settings.AI_IMAGE_MODEL,
        size,
        len(image_data),
        scrub(prompt),
    )
    return image_data


def ai_edit_image(source_data: bytes, prompt: str, size: str = DEFAULT_SIZE) -> bytes:
    """Edit an image using the configured AI backend.

    Args:
        source_data: Raw bytes of the source image.
        prompt: Text instruction describing the desired edit.
        size: Output size. Must be one of VALID_SIZES; defaults to
              '1024x1024' if an invalid value is given.

    Returns:
        Raw bytes of the edited image.

    Raises:
        ValueError: If *prompt* is empty or AI is not configured.
        ImageGenerationError: If every attempt failed, on the OpenAI endpoint
            and, where the backend is not OpenAI, on Ollama's own.
    """
    if not prompt or not prompt.strip():
        raise ValueError("prompt is required")

    client = get_image_client()
    if not client:
        raise ValueError("AI is not configured")

    size = normalize_size(size)

    logger.info(
        "Starting image edit: model=%s size=%s prompt=%.80s",
        settings.AI_IMAGE_MODEL,
        size,
        scrub(prompt),
    )

    def attempt():
        image_file = io.BytesIO(source_data)
        image_file.name = "image.png"
        try:
            image_data = _edit_via_openai(client, image_file, prompt, size)
        except Exception as exc:
            if is_openai(settings.AI_IMAGE_BASE_URL or settings.AI_BASE_URL):
                raise
            openai_error = exc
        else:
            logger.info(
                "Image edited via OpenAI endpoint: model=%s bytes=%d",
                settings.AI_IMAGE_MODEL,
                len(image_data),
            )
            return image_data

        logger.info(
            "OpenAI images.edit failed (%s), falling back to Ollama native API",
            scrub(str(openai_error)),
        )
        try:
            image_data = _edit_via_ollama(source_data, prompt)
        except Exception as exc:
            logger.info("Ollama native API failed too: %s", scrub(str(exc)))
            # The fallback's error tells what happened only where it is the
            # one endpoint the backend has.
            if _lacks_endpoint(openai_error) and not _lacks_endpoint(exc):
                raise
            raise openai_error from None
        logger.info(
            "Image edited via Ollama native API: model=%s bytes=%d",
            settings.AI_IMAGE_MODEL,
            len(image_data),
        )
        return image_data

    return _run_with_retry(attempt, "edit", prompt)


def normalize_size(size):
    return size if size in VALID_SIZES else DEFAULT_SIZE


def closest_size(width, height):
    """The size of VALID_SIZES whose proportions are nearest to a picture of
    *width* x *height*: an edit in another shape crops or stretches it."""

    def distance(size):
        size_width, size_height = map(int, size.split("x"))
        return abs(math.log((width / height) / (size_width / size_height)))

    return min(VALID_SIZES, key=distance)


def _decode_first_image(response) -> bytes:
    """Extract the first image of an OpenAI-shaped response, or b'' if unusable."""
    data = getattr(response, "data", None) or []
    b64 = data[0].b64_json if data else None
    if not b64:
        return b""
    try:
        return base64.b64decode(b64)
    except binascii.Error, ValueError:
        return b""


def _backend_status(exc: BaseException) -> int | None:
    """The HTTP status the backend answered with, None when it answered none."""
    import httpx2
    from openai import APIStatusError

    if isinstance(exc, (APIStatusError, httpx2.HTTPStatusError)):
        return exc.response.status_code
    return None


def _lacks_endpoint(exc: BaseException) -> bool:
    return _backend_status(exc) in NO_ENDPOINT_STATUSES


def _is_retryable(status: int | None) -> bool:
    """Whether an identical call still has a chance of succeeding."""
    return status is None or status in RETRYABLE_STATUSES or status >= 500


def _run_with_retry(operation, op: str, prompt: str) -> bytes:
    """Call *operation* until it returns image bytes, retrying transient failures.

    Image backends fail shallowly and often: a rate limit, an upstream 5xx,
    or a 200 carrying an empty payload. A single hiccup used to reach the
    model as a tool error, and a model asked for several images answers with
    the ones that worked instead of calling the tool again - so the retry
    happens here, before the failure is ever visible to it.

    Raises:
        ImageGenerationError: carrying the number of attempts made.
    """
    from ..metrics import AI_IMAGE_REQUESTS

    attempts = max(1, settings.AI_IMAGE_MAX_ATTEMPTS)
    delay = max(0.0, settings.AI_IMAGE_RETRY_DELAY)

    for attempt in range(1, attempts + 1):
        try:
            image_data = operation()
        except Exception as exc:
            failure = exc
        else:
            if image_data:
                AI_IMAGE_REQUESTS.labels(
                    model=settings.AI_IMAGE_MODEL,
                    op=op,
                    status="ok",
                ).inc()
                return image_data
            failure = ImageGenerationError("the image model returned no image")

        AI_IMAGE_REQUESTS.labels(
            model=settings.AI_IMAGE_MODEL,
            op=op,
            status="error",
        ).inc()

        status = _backend_status(failure)
        rejected = not _is_retryable(status)
        if attempt >= attempts or rejected:
            break

        logger.warning(
            "Image %s attempt %d/%d failed (%s), retrying in %.1fs: prompt=%.80s",
            op,
            attempt,
            attempts,
            failure,
            delay,
            scrub(prompt),
        )
        if delay:
            time.sleep(delay)
        delay *= 2

    logger.error(
        "Image %s failed after %d attempt(s): model=%s rejected=%s "
        "error=%s prompt=%.80s",
        op,
        attempt,
        settings.AI_IMAGE_MODEL,
        rejected,
        failure,
        scrub(prompt),
    )
    raise ImageGenerationError(
        str(failure), attempts=attempt, rejected=rejected, status=status
    ) from failure


def _edit_via_openai(client, image_file, prompt, size):
    """Try editing via the OpenAI-compatible /v1/images/edits endpoint."""
    response = client.images.edit(
        model=settings.AI_IMAGE_MODEL,
        image=image_file,
        prompt=prompt,
        size=size,
        n=1,
        response_format="b64_json",
    )
    image_data = _decode_first_image(response)
    if not image_data:
        raise RuntimeError("OpenAI images.edit returned no image")
    return image_data


def _edit_via_ollama(source_data, prompt):
    """Fallback: use Ollama native /api/generate with images param (img2img)."""
    import httpx2

    base_url = (settings.AI_IMAGE_BASE_URL or settings.AI_BASE_URL or "").rstrip("/")
    if base_url.endswith("/v1"):
        base_url = base_url[:-3]
    resp = httpx2.post(
        f"{base_url}/api/generate",
        json={
            "model": settings.AI_IMAGE_MODEL,
            "prompt": prompt,
            "images": [base64.b64encode(source_data).decode()],
            "stream": False,
        },
        timeout=settings.AI_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    # Ollama returns 'image' (singular) for img2img
    result_b64 = data.get("image") or ""
    if not result_b64:
        raise RuntimeError(
            f"no image returned from Ollama - response keys: {list(data.keys())}"
        )
    return base64.b64decode(result_b64)
