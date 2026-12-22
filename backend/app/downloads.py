"""The one way a download names its file (review RA11-8: a Cyrillic or CJK plan name in the
Content-Disposition header could not be encoded as Latin-1 and the PDF pack answered 500)."""

from __future__ import annotations

import re
from urllib.parse import quote


def content_disposition(filename: str) -> str:
    """``attachment`` with an ASCII fallback name and the real name in RFC 5987 form, so any
    script is kept and nothing outside Latin-1 reaches the header."""
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"
