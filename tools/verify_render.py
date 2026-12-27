#!/usr/bin/env python3
"""Dev-only visual verification: decode every src/tvg/*.tvg with an independent
TinyVG v1 reader, render it and compare against the original Lucide SVG.

Requires: cairosvg, Pillow (NOT needed by package consumers).
    python tools/verify_render.py --tarball lucide-static-1.94.0.tgz [--sheet out.png]
"""
import argparse, io, re, struct, sys, tarfile
from pathlib import Path

import cairosvg
from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parent.parent


class R:
    def __init__(s, b): s.b, s.i = b, 0
    def u8(s): v = s.b[s.i]; s.i += 1; return v
    def var(s):
        v = sh = 0
        while True:
            c = s.u8(); v |= (c & 0x7F) << sh; sh += 7
            if not c & 0x80: return v


def decode(b):
    """TinyVG v1 -> list of (kind, svg_path_d, line_width). Default range + RGBA8888 only
    for colours (enough for this package, errors otherwise)."""
    r = R(b)
    assert r.u8() == 0x72 and r.u8() == 0x56 and r.u8() == 1, "magic/version"
    p = r.u8(); scale, cenc, rng = p & 15, (p >> 4) & 3, p >> 6
    assert rng == 0 and cenc == 0
    w, h = struct.unpack_from("<HH", b, r.i); r.i += 4
    ncol = r.var(); r.i += 4 * ncol
    def unit():
        v = struct.unpack_from("<h", b, r.i)[0]; r.i += 2; return v / (1 << scale)
    def pt(): return unit(), unit()
    def style(kind):
        if kind == 0: r.var()
        else: pt(); pt(); r.var(); r.var()
    def path(nseg):
        lens = [r.var() + 1 for _ in range(nseg)]
        d = []
        for n in lens:
            x, y = pt(); d.append(f"M{x} {y}"); sx, sy = x, y
            for _ in range(n):
                tag = r.u8(); ins = tag & 7
                if tag & 0x10: unit()
                if ins == 0: x, y = pt(); d.append(f"L{x} {y}")
                elif ins == 1: x = unit(); d.append(f"L{x} {y}")
                elif ins == 2: y = unit(); d.append(f"L{x} {y}")
                elif ins == 3:
                    a = pt(); c = pt(); x, y = pt(); d.append(f"C{a[0]} {a[1]} {c[0]} {c[1]} {x} {y}")
                elif ins == 4:
                    f = r.u8(); rad = unit(); x, y = pt()
                    d.append(f"A{rad} {rad} 0 {f & 1} {0 if f & 2 else 1} {x} {y}")
                elif ins == 5:
                    f = r.u8(); rx = unit(); ry = unit(); rot = unit(); x, y = pt()
                    d.append(f"A{rx} {ry} {rot} {f & 1} {0 if f & 2 else 1} {x} {y}")
                elif ins == 6: d.append("Z"); x, y = sx, sy
                elif ins == 7:
                    a = pt(); x, y = pt(); d.append(f"Q{a[0]} {a[1]} {x} {y}")
                else: raise ValueError("bad instruction")
        return " ".join(d)
    out = []
    while True:
        c = r.u8(); cmd, ps = c & 63, c >> 6
        if cmd == 0: break
        if cmd == 7:
            n = r.var() + 1; style(ps); lw = unit(); out.append(("stroke", path(n), lw))
        elif cmd == 10:
            x = r.u8(); n = (x & 63) + 1; style(ps); style(x >> 6); lw = unit()
            out.append(("fillstroke", path(n), lw))
        elif cmd == 3:
            n = r.var() + 1; style(ps); out.append(("fill", path(n), 0))
        else:
            raise ValueError(f"command {cmd} not used by zlucide")
    assert r.i == len(b), "trailing bytes"
    return w, h, out


def tvg_to_svg(b):
    w, h, cmds = decode(b)
    parts = []
    for kind, d, lw in cmds:
        fill = "#000" if kind != "stroke" else "none"
        stroke = f'stroke="#000" stroke-width="{lw}"' if kind != "fill" else ""
        parts.append(f'<path d="{d}" fill="{fill}" {stroke} stroke-linecap="round" stroke-linejoin="round"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{"".join(parts)}</svg>'


RECT_RE = re.compile(r"<rect\b([^>]*)/>")


def rect_as_arcs(svg):
    """cairosvg rasterises some pill-shaped <rect rx> slightly off (verified against an
    equivalent arc path), so the reference uses the exact SVG-spec arc path instead."""
    def sub(m):
        at = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        x, y = float(at.get("x", 0)), float(at.get("y", 0))
        w, h = float(at["width"]), float(at["height"])
        rx, ry = at.get("rx"), at.get("ry")
        rx = float(rx) if rx is not None else (float(ry) if ry is not None else 0.0)
        ry = float(ry) if ry is not None else rx
        rx, ry = min(rx, w / 2), min(ry, h / 2)
        if rx <= 0 or ry <= 0:
            d = f"M{x} {y}h{w}v{h}h{-w}Z"
        else:
            a = lambda dx, dy: f"A{rx} {ry} 0 0 1 {dx} {dy}"
            d = (f"M{x+rx} {y}H{x+w-rx}{a(x+w, y+ry)}V{y+h-ry}{a(x+w-rx, y+h)}"
                 f"H{x+rx}{a(x, y+h-ry)}V{y+ry}{a(x+rx, y)}Z")
        fill = f' fill="{at["fill"]}"' if "fill" in at else ""
        return f'<path d="{d}"{fill} />'
    return RECT_RE.sub(sub, svg)


def raster(svg, px):
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=px, output_height=px)
    return Image.open(io.BytesIO(png)).convert("RGBA").getchannel("A")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tarball", required=True)
    ap.add_argument("--px", type=int, default=96)
    ap.add_argument("--sheet")
    ap.add_argument("--sheet-names", default="")
    a = ap.parse_args()
    svgs = {}
    with tarfile.open(a.tarball) as tf:
        for m in tf.getmembers():
            if m.name.startswith("package/icons/") and m.name.endswith(".svg"):
                svgs[m.name[14:-4]] = tf.extractfile(m).read().decode().replace("currentColor", "#000")
                svgs[m.name[14:-4]] = rect_as_arcs(svgs[m.name[14:-4]])
    worst = []
    files = sorted((ROOT / "src" / "tvg").glob("*.tvg"))
    for f in files:
        mine = raster(tvg_to_svg(f.read_bytes()), a.px)
        ref = raster(svgs[f.stem], a.px)
        diff = ImageChops.difference(mine, ref)
        bad = sum(1 for v in diff.get_flattened_data() if v > 96)
        ink = max(1, sum(1 for v in ref.get_flattened_data() if v > 96))
        worst.append((bad / ink, bad, f.stem))
    worst.sort(reverse=True)
    print(f"compared {len(files)} icons at {a.px}px")
    print("worst 8 (fraction of ink pixels differing by >96/255 alpha):")
    for frac, bad, n in worst[:8]:
        print(f"  {n:40s} {bad:5d} px  {frac:.4%}")
    fails = [w for w in worst if w[0] > 0.01]
    if a.sheet:
        names = [n for n in a.sheet_names.split(",") if n] or [w[2] for w in worst[:12]]
        cell = 120
        sheet = Image.new("RGB", (cell * 2 + 220, cell * len(names)), "white")
        dr = ImageDraw.Draw(sheet)
        for i, n in enumerate(names):
            for j, svg in enumerate((svgs[n], tvg_to_svg((ROOT / "src/tvg" / f"{n}.tvg").read_bytes()))):
                img = Image.new("RGB", (a.px, a.px), "white")
                img.paste((0, 0, 0), mask=raster(svg, a.px))
                sheet.paste(img, (j * cell + 12, i * cell + 12))
            dr.text((cell * 2 + 10, i * cell + 50), f"{n}\nleft: SVG  right: TVG", fill="black")
        sheet.save(a.sheet)
    if fails:
        print(f"FAIL: {len(fails)} icons exceed 1% differing ink pixels"); sys.exit(1)
    print("OK: all icons within 1% differing ink pixels")


if __name__ == "__main__":
    main()
