"""Generate dark-theme overrides from hard-coded light colours in globals.css.

Usage (from frontend/):  python3 scripts/gen_dark.py app/globals.css > /tmp/g.css && mv /tmp/g.css app/globals.css

Everything from the GENERATED marker to the end of the file is replaced, so
hand-written dark-mode rules must live above the marker. Only neutral greys and
whites are remapped to theme tokens; tinted status colours are left alone.
"""
import re, sys
css = open(sys.argv[1]).read()
marker = "/* ==== GENERATED DARK OVERRIDES"
if marker in css:
    css = css[:css.index(marker)]
body = css
# strip comments
body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)

def lum(hexs):
    h = hexs.lstrip("#")
    if len(h) == 3: h = "".join(c*2 for c in h)
    r, g, b = (int(h[i:i+2], 16) for i in (0, 2, 4))
    return (0.2126*r + 0.7152*g + 0.0722*b) / 255

def neutral(hexs, tol=22):
    h = hexs.lstrip("#")
    if len(h) == 3: h = "".join(c*2 for c in h)
    r, g, b = (int(h[i:i+2], 16) for i in (0, 2, 4))
    return max(r, g, b) - min(r, g, b) <= tol

out = []
# naive rule walker that tracks @media blocks
pos = 0
rule_re = re.compile(r"([^{}]+)\{([^{}]*)\}")
for m in rule_re.finditer(body):
    sel, decl = m.group(1).strip(), m.group(2)
    if sel.startswith("@") or not sel or "keyframes" in sel or re.match(r"^(from|to|\d+%)", sel):
        continue
    if sel.startswith(":root") or "data-theme" in sel or sel in ("html", "body"):
        continue
    props = []
    # Text sitting on a tinted/brand background (e.g. dark text on orange) keeps its colour.
    tinted_bg = any(
        not neutral(h)
        for k2, v2 in (d.split(":", 1) for d in decl.split(";") if ":" in d)
        if k2.strip().lower() in ("background", "background-color")
        for h in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", v2)
    )
    for d in decl.split(";"):
        if ":" not in d: continue
        k, v = d.split(":", 1)
        k, v = k.strip().lower(), v.strip()
        if "var(" in v: continue
        hexes = re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", v)
        is_white = v.lower() in ("white", "#fff", "#ffffff") or bool(re.search(r"rgba?\(\s*255\s*,\s*255\s*,\s*255", v))
        if k in ("background", "background-color"):
            if "gradient" in v and hexes and all(lum(h) > 0.85 and neutral(h) for h in hexes):
                props.append(f"background: var(--panel) !important")
            elif is_white or (len(hexes) == 1 and lum(hexes[0]) > 0.9 and neutral(hexes[0]) and "gradient" not in v and "url(" not in v):
                props.append(f"background-color: {'var(--panel)' if is_white or lum(hexes[0]) > 0.97 else 'var(--panel-2)'} !important")
        elif k == "color" and not tinted_bg and len(hexes) == 1 and lum(hexes[0]) < 0.35 and neutral(hexes[0], 40):
            props.append(f"color: {'var(--text)' if lum(hexes[0]) < 0.2 else 'var(--text-2)'} !important")
        elif k in ("border-color", "border", "border-bottom", "border-top", "border-left", "border-right") and len(hexes) == 1 and lum(hexes[0]) > 0.8 and neutral(hexes[0]):
            props.append(f"border-color: var(--border) !important")
    if props:
        sels = ", ".join(f'html[data-theme="dark"] {s.strip()}' for s in sel.split(",") if s.strip())
        out.append(f"{sels} {{ {'; '.join(dict.fromkeys(props))}; }}")
print(css.rstrip() + "\n\n" + marker + " (python3 scripts/gen_dark.py app/globals.css; keep hand-written rules above this line) ==== */\n" + "\n".join(out) + "\n")
print(f"{len(out)} rules", file=sys.stderr)
