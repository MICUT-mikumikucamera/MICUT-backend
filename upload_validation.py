"""Same original-image checks for multipart and direct Storage uploads."""
import io

from PIL import Image

from errors import AppError

MAX_SIZE = 10 * 1024 * 1024


def validate_capture(capture):
    crop = capture.crop
    if (capture.w <= 0 or capture.h <= 0 or capture.rotation != 0 or
            (crop and (crop.x + crop.width > capture.w or crop.y + crop.height > capture.h))):
        raise AppError("INVALID_REQUEST")


def validate_photo(data, capture):
    if len(data) > MAX_SIZE:
        raise AppError("UPLOAD_TOO_LARGE")
    if data.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    else:
        raise AppError("UPLOAD_INVALID_FORMAT")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            size = image.size
    except (OSError, Image.DecompressionBombError):
        raise AppError("UPLOAD_INVALID_FORMAT")
    validate_capture(capture)
    if size != (capture.w, capture.h):
        raise AppError("INVALID_REQUEST")
    return ext
