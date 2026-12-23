"""Tiny PDF text extractor for reportlab output (no pypdf in the venv).
Text-showing fragments inside one BT..ET block are joined without a separator
(reportlab splits a line at '<' / '>' into several Tj), blocks by newlines."""
import base64, re, zlib


def pdf_text(data: bytes) -> str:
    out = []
    for m in re.finditer(rb"(?<!end)stream\r?\n(.*?)\s*endstream", data, re.S):
        head = data[max(0, m.start() - 300):m.start()].rsplit(b"obj", 1)[-1]
        raw = m.group(1)
        if b"ASCII85Decode" in head:
            raw = raw.strip()
            raw = base64.a85decode(raw[:-2] if raw.endswith(b"~>") else raw)
        if b"FlateDecode" in head:
            raw = zlib.decompress(raw)
        for bt in re.finditer(rb"BT(.*?)ET", raw, re.S):
            parts = [re.sub(rb"\\([()\\])", rb"\1", t.group(1)).decode("latin-1")
                     for t in re.finditer(rb"\(((?:\\.|[^\\)])*)\)\s*Tj", bt.group(1))]
            if parts:
                out.append("".join(parts))
    return "\n".join(out)
