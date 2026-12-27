#!/usr/bin/env python3
"""zlucide generator: Lucide SVG (pinned lucide-static release) -> TinyVG + Zig sources.

Deterministic: same pinned tarball => byte-identical output (sorted names, no
timestamps, fixed-point quantisation). Only the Python standard library is used.

Usage:
    python tools/generate.py                       # download pinned tarball from npm
    python tools/generate.py --tarball lucide-static-1.94.0.tgz   # offline
    python tools/generate.py --check               # verify committed output is up to date
    python tools/generate.py --lucide-repo PATH    # optional: read categories from a
                                                   # lucide git checkout (icons/*.json)

Consumers of the Zig package never need to run this script.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

# --------------------------------------------------------------------------- pin
LUCIDE_PACKAGE = "lucide-static"
LUCIDE_VERSION = "1.94.0"
LUCIDE_INTEGRITY = (
    "sha512-g/BZwgqPboPZwtf7CUJgHCK//zBBzVB4xbFRSBEgY6vad5fFY+YkgIWvRtsxQHnW8QM1WlAkrL/wD48xk8QmuQ=="
)
DEFAULT_REGISTRY = os.environ.get("NPM_REGISTRY", "https://registry.npmjs.org")

ROOT = Path(__file__).resolve().parent.parent

# ----------------------------------------------------------------- TinyVG params
TVG_SCALE = 8                 # Unit = i16 / 2^8 -> 1/256 px precision, range +-127.99
CANVAS = 24
STROKE_WIDTH = 2.0
KAPPA = 0.5522847498307936    # quarter-circle cubic approximation constant

CMD_END = 0
CMD_DRAW_LINE_PATH = 7
CMD_OUTLINE_FILL_PATH = 10
EL_LINE, EL_HORIZ, EL_VERT, EL_CUBIC, EL_CLOSE = 0, 1, 2, 3, 6

ZIG_KEYWORDS = {
    "addrspace", "align", "allowzero", "and", "anyframe", "anytype", "asm", "async",
    "await", "break", "callconv", "catch", "comptime", "const", "continue", "defer",
    "else", "enum", "errdefer", "error", "export", "extern", "fn", "for", "if", "inline",
    "linksection", "noalias", "noinline", "nosuspend", "opaque", "or", "orelse", "packed",
    "pub", "resume", "return", "struct", "suspend", "switch", "test", "threadlocal",
    "try", "union", "unreachable", "usingnamespace", "var", "volatile", "while",
}
ZIG_PRIMITIVES = {
    "anyerror", "anyframe", "anyopaque", "bool", "c_char", "c_int", "c_long",
    "c_longdouble", "c_longlong", "c_short", "c_uint", "c_ulong", "c_ulonglong",
    "c_ushort", "comptime_float", "comptime_int", "f16", "f32", "f64", "f80", "f128",
    "false", "isize", "noreturn", "null", "true", "type", "undefined", "usize", "void",
}
INT_TYPE_RE = re.compile(r"^[iu][0-9]+$")


def zig_member(kebab: str) -> str:
    """Identifier as written after `icons.` - zig fmt unquotes primitives there."""
    ident = zig_ident(kebab)
    bare = ident[2:-1] if ident.startswith('@"') else ident
    return ident if bare in ZIG_KEYWORDS else bare


def zig_list(items) -> str:
    if not items:
        return "&.{}"
    if len(items) == 1:
        return "&.{" + zstr(items[0]) + "}"
    return "&.{ " + ", ".join(zstr(x) for x in items) + " }"


def zig_ident(kebab: str) -> str:
    name = kebab.replace("-", "_")
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise ValueError(f"unexpected characters in icon name {kebab!r}")
    if name[0].isdigit():
        name = "_" + name  # numeric prefix -> plain identifier
    if name in ZIG_KEYWORDS or name in ZIG_PRIMITIVES or INT_TYPE_RE.match(name):
        return f'@"{name}"'
    return name


# ------------------------------------------------------------------ SVG parsing
NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


class PathTokenizer:
    def __init__(self, d: str):
        self.s, self.i = d, 0

    def _ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n,":
            self.i += 1

    def done(self):
        self._ws()
        return self.i >= len(self.s)

    def peek_cmd(self):
        self._ws()
        if self.i < len(self.s) and self.s[self.i].isalpha():
            return self.s[self.i]
        return None

    def cmd(self):
        c = self.peek_cmd()
        if c is None:
            raise ValueError(f"expected command at {self.i} in {self.s!r}")
        self.i += 1
        return c

    def num(self) -> float:
        self._ws()
        m = NUM_RE.match(self.s, self.i)
        if not m:
            raise ValueError(f"expected number at {self.i} in {self.s!r}")
        self.i = m.end()
        return float(m.group())

    def flag(self) -> bool:
        self._ws()
        c = self.s[self.i]
        if c not in "01":
            raise ValueError(f"expected arc flag at {self.i} in {self.s!r}")
        self.i += 1
        return c == "1"

    def has_num(self):
        self._ws()
        return self.i < len(self.s) and (self.s[self.i] in "+-." or self.s[self.i].isdigit())


def arc_to_cubics(x1, y1, rx, ry, phi_deg, large, sweep, x2, y2):
    """SVG endpoint arc -> list of cubic control tuples (SVG 1.1 F.6.5 / F.6.6)."""
    if (x1, y1) == (x2, y2):
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [("L", x2, y2)]
    phi = math.radians(phi_deg % 360)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    th1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dth = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dth > 0:
        dth -= 2 * math.pi
    elif sweep and dth < 0:
        dth += 2 * math.pi
    n = max(1, math.ceil(abs(dth) / (math.pi / 2) - 1e-9))
    step = dth / n
    t = 4 / 3 * math.tan(step / 4)
    out = []
    a = th1
    for k in range(n):
        b = a + step
        ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
        p1 = (ca - t * sa, sa + t * ca)
        p2 = (cb + t * sb, sb - t * cb)
        p3 = (cb, sb)

        def tr(p):
            x, y = p[0] * rx, p[1] * ry
            return (cp * x - sp * y + cx, sp * x + cp * y + cy)

        q1, q2, q3 = tr(p1), tr(p2), tr(p3)
        if k == n - 1:
            q3 = (x2, y2)  # land exactly on the endpoint
        out.append(("C", *q1, *q2, *q3))
        a = b
    return out


def parse_path(d: str):
    """Return list of subpaths: (start_xy, [ops]) with ops L/C/Z in absolute coords."""
    tk = PathTokenizer(d)
    subpaths = []
    cur = None
    x = y = sx = sy = 0.0
    last_c2 = None  # reflection point for S
    last_q = None   # reflection point for T
    cmd = None
    closed = False

    def ensure_open():
        nonlocal cur, closed
        if cur is None or closed:
            cur = ((x, y), [])
            subpaths.append(cur)
            closed = False

    while not tk.done():
        c = tk.peek_cmd()
        if c is not None:
            cmd = tk.cmd()
        elif cmd is None:
            raise ValueError(f"path must start with a command: {d!r}")
        rel = cmd.islower()
        C = cmd.upper()
        if C == "Z":
            if cur is not None and not closed:
                cur[1].append(("Z",))
                closed = True
            x, y = sx, sy
            last_c2 = last_q = None
            cmd = None if tk.peek_cmd() is not None or tk.done() else cmd
            continue
        if C == "M":
            nx, ny = tk.num(), tk.num()
            if rel:
                nx, ny = x + nx, y + ny
            x, y, sx, sy = nx, ny, nx, ny
            cur = ((x, y), [])
            subpaths.append(cur)
            closed = False
            cmd = "l" if rel else "L"   # implicit lineto
            last_c2 = last_q = None
            continue
        ensure_open()
        ops = cur[1]
        if C == "L":
            nx, ny = tk.num(), tk.num()
            if rel:
                nx, ny = x + nx, y + ny
            ops.append(("L", nx, ny)); x, y = nx, ny; last_c2 = last_q = None
        elif C == "H":
            nx = tk.num() + (x if rel else 0)
            ops.append(("L", nx, y)); x = nx; last_c2 = last_q = None
        elif C == "V":
            ny = tk.num() + (y if rel else 0)
            ops.append(("L", x, ny)); y = ny; last_c2 = last_q = None
        elif C in "CS":
            if C == "C":
                x1, y1 = tk.num(), tk.num()
                if rel:
                    x1, y1 = x + x1, y + y1
            else:
                x1, y1 = (2 * x - last_c2[0], 2 * y - last_c2[1]) if last_c2 else (x, y)
            x2, y2, nx, ny = tk.num(), tk.num(), tk.num(), tk.num()
            if rel:
                x2, y2, nx, ny = x + x2, y + y2, x + nx, y + ny
            ops.append(("C", x1, y1, x2, y2, nx, ny))
            last_c2 = (x2, y2); last_q = None; x, y = nx, ny
        elif C in "QT":
            if C == "Q":
                qx, qy = tk.num(), tk.num()
                if rel:
                    qx, qy = x + qx, y + qy
            else:
                qx, qy = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
            nx, ny = tk.num(), tk.num()
            if rel:
                nx, ny = x + nx, y + ny
            # exact quadratic -> cubic elevation
            ops.append(("C", x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y),
                        nx + 2 / 3 * (qx - nx), ny + 2 / 3 * (qy - ny), nx, ny))
            last_q = (qx, qy); last_c2 = None; x, y = nx, ny
        elif C == "A":
            rx, ry, rot = tk.num(), tk.num(), tk.num()
            large, sweep = tk.flag(), tk.flag()
            nx, ny = tk.num(), tk.num()
            if rel:
                nx, ny = x + nx, y + ny
            ops.extend(arc_to_cubics(x, y, rx, ry, rot, large, sweep, nx, ny))
            x, y = nx, ny; last_c2 = last_q = None
        else:
            raise ValueError(f"unsupported path command {cmd!r} in {d!r}")
    return [sp for sp in subpaths if sp[1]]


def fnum(el, name, default=0.0):
    v = el.get(name)
    return float(v) if v is not None else default


def ellipse_path(cx, cy, rx, ry):
    k = KAPPA
    return ((cx + rx, cy), [
        ("C", cx + rx, cy + k * ry, cx + k * rx, cy + ry, cx, cy + ry),
        ("C", cx - k * rx, cy + ry, cx - rx, cy + k * ry, cx - rx, cy),
        ("C", cx - rx, cy - k * ry, cx - k * rx, cy - ry, cx, cy - ry),
        ("C", cx + k * rx, cy - ry, cx + rx, cy - k * ry, cx + rx, cy),
        ("Z",),
    ])


def rect_path(x, y, w, h, rx, ry):
    if rx is None and ry is None:
        rx = ry = 0.0
    elif rx is None:
        rx = ry
    elif ry is None:
        ry = rx
    rx, ry = min(rx, w / 2), min(ry, h / 2)
    if rx <= 0 or ry <= 0:
        return ((x, y), [("L", x + w, y), ("L", x + w, y + h), ("L", x, y + h), ("Z",)])
    k = 1 - KAPPA
    ops = []
    ops.append(("L", x + w - rx, y))
    ops.append(("C", x + w - k * rx, y, x + w, y + k * ry, x + w, y + ry))
    ops.append(("L", x + w, y + h - ry))
    ops.append(("C", x + w, y + h - k * ry, x + w - k * rx, y + h, x + w - rx, y + h))
    ops.append(("L", x + rx, y + h))
    ops.append(("C", x + k * rx, y + h, x, y + h - k * ry, x, y + h - ry))
    ops.append(("L", x, y + ry))
    ops.append(("C", x, y + k * ry, x + k * rx, y, x + rx, y))
    ops.append(("Z",))
    # drop zero-length straight edges (e.g. pill shapes)
    ops = [o for i, o in enumerate(ops) if not (o[0] == "L" and _same_as_prev(ops, i, (x + rx, y)))]
    return ((x + rx, y), ops)


def _same_as_prev(ops, i, start):
    prev = start if i == 0 else ops[i - 1][-2:]
    return abs(prev[0] - ops[i][1]) < 1e-9 and abs(prev[1] - ops[i][2]) < 1e-9


def points(s):
    vals = [float(v) for v in NUM_RE.findall(s)]
    return list(zip(vals[0::2], vals[1::2]))


SVG_NS = "{http://www.w3.org/2000/svg}"


def svg_to_shapes(svg_text: str, name: str):
    """Return list of (filled: bool, subpaths)."""
    root = ET.fromstring(svg_text)
    if root.get("viewBox") != "0 0 24 24":
        raise ValueError(f"{name}: unexpected viewBox {root.get('viewBox')}")
    for attr, want in (("stroke-width", "2"), ("stroke-linecap", "round"),
                       ("stroke-linejoin", "round"), ("fill", "none")):
        if root.get(attr) != want:
            raise ValueError(f"{name}: unexpected root {attr}={root.get(attr)!r}")
    shapes = []
    for el in root:
        tag = el.tag.replace(SVG_NS, "")
        fill = el.get("fill")
        if fill not in (None, "none", "currentColor"):
            raise ValueError(f"{name}: unsupported fill {fill!r}")
        for a in ("stroke", "stroke-width", "transform", "opacity", "stroke-dasharray"):
            if el.get(a) is not None:
                raise ValueError(f"{name}: unsupported attribute {a} on <{tag}>")
        filled = fill == "currentColor"
        if tag == "path":
            sps = parse_path(el.get("d"))
        elif tag == "circle":
            r = fnum(el, "r")
            sps = [ellipse_path(fnum(el, "cx"), fnum(el, "cy"), r, r)]
        elif tag == "ellipse":
            sps = [ellipse_path(fnum(el, "cx"), fnum(el, "cy"), fnum(el, "rx"), fnum(el, "ry"))]
        elif tag == "rect":
            rx = float(el.get("rx")) if el.get("rx") is not None else None
            ry = float(el.get("ry")) if el.get("ry") is not None else None
            sps = [rect_path(fnum(el, "x"), fnum(el, "y"), fnum(el, "width"), fnum(el, "height"), rx, ry)]
        elif tag == "line":
            sps = [((fnum(el, "x1"), fnum(el, "y1")), [("L", fnum(el, "x2"), fnum(el, "y2"))])]
        elif tag in ("polyline", "polygon"):
            pts = points(el.get("points"))
            ops = [("L", px, py) for px, py in pts[1:]]
            if tag == "polygon":
                ops.append(("Z",))
            sps = [(pts[0], ops)] if ops else []
        else:
            raise ValueError(f"{name}: unsupported element <{tag}>")
        if sps:
            shapes.append((filled, sps))
    return shapes


# -------------------------------------------------------------- TinyVG encoder
def varuint(n: int) -> bytes:
    if n < 0:
        raise ValueError("negative VarUInt")
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def q(v: float) -> int:
    r = int(round(v * (1 << TVG_SCALE)))
    if not -32768 <= r <= 32767:
        raise ValueError(f"coordinate {v} out of TinyVG default range")
    return r


def unit(v: float) -> bytes:
    return q(v).to_bytes(2, "little", signed=True)


def encode_path(subpaths) -> bytes:
    """TinyVG Path: segment lengths, then (start point, instructions) per segment."""
    lens = bytearray()
    body = bytearray()
    for (sx, sy), ops in subpaths:
        lens += varuint(len(ops) - 1)
        body += unit(sx) + unit(sy)
        cx, cy = q(sx), q(sy)  # track quantised pen to emit H/V exactly
        for op in ops:
            if op[0] == "L":
                nx, ny = q(op[1]), q(op[2])
                if ny == cy and nx != cx:
                    body.append(EL_HORIZ); body += nx.to_bytes(2, "little", signed=True)
                elif nx == cx and ny != cy:
                    body.append(EL_VERT); body += ny.to_bytes(2, "little", signed=True)
                else:
                    body.append(EL_LINE)
                    body += nx.to_bytes(2, "little", signed=True) + ny.to_bytes(2, "little", signed=True)
                cx, cy = nx, ny
            elif op[0] == "C":
                body.append(EL_CUBIC)
                for v in op[1:]:
                    body += unit(v)
                cx, cy = q(op[5]), q(op[6])
            elif op[0] == "Z":
                body.append(EL_CLOSE)
            else:
                raise AssertionError(op)
    return bytes(lens + body)


def encode_tvg(shapes) -> bytes:
    out = bytearray(b"\x72\x56\x01")
    # scale (u4) | color_encoding RGBA8888 = 0 (u2) | coordinate_range default = 0 (u2)
    out.append(TVG_SCALE & 0x0F)
    out += CANVAS.to_bytes(2, "little") * 2
    out += varuint(1)                  # one palette entry: opaque black ("currentColor")
    out += bytes((0, 0, 0, 255))
    flat_style = varuint(0)            # style kind 0 = flat colour, colour index 0
    stroke_sps = [sp for filled, sps in shapes if not filled for sp in sps]
    if stroke_sps:
        out.append(CMD_DRAW_LINE_PATH | (0 << 6))
        out += varuint(len(stroke_sps) - 1)
        out += flat_style + unit(STROKE_WIDTH)
        out += encode_path(stroke_sps)
    for filled, sps in shapes:
        if not filled:
            continue
        if len(sps) > 64:
            raise ValueError("outline fill path supports at most 64 segments")
        out.append(CMD_OUTLINE_FILL_PATH | (0 << 6))
        out.append((len(sps) - 1) | (0 << 6))   # segment_count-1 (u6) | line style kind (u2)
        out += flat_style + flat_style + unit(STROKE_WIDTH)
        out += encode_path(sps)
    out.append(CMD_END)
    return bytes(out)


# ------------------------------------------------------------------ source I/O
def fetch_tarball(args) -> bytes:
    if args.tarball:
        data = Path(args.tarball).read_bytes()
    else:
        url = f"{args.registry.rstrip('/')}/{LUCIDE_PACKAGE}/-/{LUCIDE_PACKAGE}-{LUCIDE_VERSION}.tgz"
        print(f"downloading {url}", file=sys.stderr)
        with urllib.request.urlopen(url, timeout=120) as r:
            data = r.read()
    got = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    if got != LUCIDE_INTEGRITY:
        raise SystemExit(f"integrity mismatch for {LUCIDE_PACKAGE}@{LUCIDE_VERSION}:\n  want {LUCIDE_INTEGRITY}\n  got  {got}")
    return data


def read_package(data: bytes):
    svgs, tags, license_text, nodes = {}, {}, None, None
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            n = m.name
            if n.startswith("package/icons/") and n.endswith(".svg"):
                svgs[n[len("package/icons/"):-4]] = tf.extractfile(m).read().decode()
            elif n == "package/tags.json":
                tags = json.loads(tf.extractfile(m).read())
            elif n == "package/icon-nodes.json":
                nodes = json.loads(tf.extractfile(m).read())
            elif n == "package/LICENSE":
                license_text = tf.extractfile(m).read().decode()
    if not svgs or nodes is None or license_text is None:
        raise SystemExit("tarball is missing icons/, icon-nodes.json or LICENSE")
    return svgs, tags, nodes, license_text


def read_categories(repo: str | None):
    cats = {}
    if not repo:
        return cats
    for p in sorted(Path(repo, "icons").glob("*.json")):
        meta = json.loads(p.read_text(encoding="utf-8"))
        cats[p.stem] = sorted(meta.get("categories", []))
    return cats


def zstr(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # JSON string escapes are valid Zig escapes for our ASCII/UTF-8 data


# ------------------------------------------------------------------- codegen
HEADER = "// GENERATED by tools/generate.py from {pkg}@{ver} - DO NOT EDIT.\n"


def generate(args, out_root: Path):
    data = fetch_tarball(args)
    svgs, tags, nodes, license_text = read_package(data)
    cats = read_categories(args.lucide_repo)

    def body(svg):
        return re.sub(r"<!--.*?-->|class=\"[^\"]*\"", "", svg, flags=re.S)

    canonical = sorted(nodes.keys())
    by_body = {}
    for n in canonical:
        by_body.setdefault(body(svgs[n]), n)
    aliases = {}
    for n in sorted(svgs):
        if n in nodes:
            continue
        tgt = by_body.get(body(svgs[n]))
        if tgt is None:
            raise SystemExit(f"alias {n} does not match any canonical icon")
        aliases[n] = tgt

    all_names = sorted(set(canonical) | set(aliases))
    idents = {n: zig_ident(n) for n in all_names}
    if len(set(idents.values())) != len(idents):
        raise SystemExit("Zig identifier collision after kebab->snake conversion")

    src = out_root / "src"
    tvg_dir = src / "tvg"
    if tvg_dir.exists():
        shutil.rmtree(tvg_dir)
    tvg_dir.mkdir(parents=True)

    sizes = {}
    for n in canonical:
        blob = encode_tvg(svg_to_shapes(svgs[n], n))
        (tvg_dir / f"{n}.tvg").write_bytes(blob)
        sizes[n] = len(blob)

    hdr = HEADER.format(pkg=LUCIDE_PACKAGE, ver=LUCIDE_VERSION)

    # icons.zig: one lazily-analysed decl per icon -> unreferenced icons are never embedded.
    lines = [hdr,
             "//! Every Lucide icon as an individual TinyVG blob (24x24, stroke width 2).\n",
             "//! Only icons you reference are analysed by the compiler and embedded in your binary.\n",
             "//! Deprecated upstream aliases are plain re-exports of their canonical icon (no extra bytes).\n\n"]
    for n in all_names:
        if n in aliases:
            lines.append(f"/// Alias of `{aliases[n]}` (deprecated upstream name).\n")
            lines.append(f"pub const {idents[n]} = {idents[aliases[n]]};\n")  # rhs is an identifier, quoting kept
        else:
            lines.append(f"pub const {idents[n]}: []const u8 = @embedFile(\"tvg/{n}.tvg\");\n")
    (src / "icons.zig").write_text("".join(lines), encoding="utf-8", newline="\n")

    # lookup.zig: opt-in, sorted table + binary search.
    lk = [hdr,
          "//! Opt-in dynamic lookup. Referencing this module embeds EVERY icon in the binary.\n\n",
          "const icons = @import(\"icons.zig\");\n\n",
          "pub const Entry = struct { name: []const u8, data: []const u8 };\n\n",
          f"pub const count: usize = {len(all_names)};\n\n",
          "/// Sorted by `name` (byte order). Includes deprecated aliases.\n",
          "pub const entries = [_]Entry{\n"]
    for n in all_names:
        lk.append(f"    .{{ .name = {zstr(n)}, .data = icons.{zig_member(n)} }},\n")
    lk.append("};\n\n")
    lk.append(LOOKUP_FNS)
    (src / "lookup.zig").write_text("".join(lk), encoding="utf-8", newline="\n")

    # catalog.zig: metadata only, no icon bytes.
    cat = [hdr,
           "//! Opt-in icon metadata for pickers/search UIs. Contains NO icon data; pair with `lookup`.\n\n",
           "pub const Icon = struct {\n",
           "    /// Upstream kebab-case id (file name / lookup key).\n    id: []const u8,\n",
           "    /// Declaration name in `icons` (without @\"\" quoting).\n    zig_name: []const u8,\n",
           "    /// Canonical id when this entry is a deprecated alias.\n    alias_of: ?[]const u8,\n",
           "    tags: []const []const u8,\n",
           "    /// Empty unless generated with `--lucide-repo` (npm packages carry no categories).\n",
           "    categories: []const []const u8,\n",
           "    /// Encoded TinyVG size in bytes.\n    tvg_size: u32,\n};\n\n",
           f"pub const lucide_version = {zstr(LUCIDE_VERSION)};\n",
           f"pub const has_categories = {'true' if cats else 'false'};\n\n",
           "pub const all = [_]Icon{\n"]
    for n in all_names:
        canon = aliases.get(n, n)
        t = tags.get(canon, [])
        cs = cats.get(canon, [])
        cat.append(
            f"    .{{ .id = {zstr(n)}, .zig_name = {zstr(idents[n].strip('@').strip(chr(34)))}, "
            f".alias_of = {zstr(aliases[n]) if n in aliases else 'null'}, "
            f".tags = {zig_list(t)}, "
            f".categories = {zig_list(cs)}, "
            f".tvg_size = {sizes[canon]} }},\n")
    cat.append("};\n\n")
    cat.append(CATALOG_FNS)
    (src / "catalog.zig").write_text("".join(cat), encoding="utf-8", newline="\n")

    (src / "upstream.zig").write_text(
        hdr + "//! Provenance of the generated assets.\n\n"
        f"pub const package = {zstr(LUCIDE_PACKAGE)};\n"
        f"pub const version = {zstr(LUCIDE_VERSION)};\n"
        f"pub const integrity = {zstr(LUCIDE_INTEGRITY)};\n"
        f"pub const license = \"ISC\";\n"
        f"pub const canonical_count: usize = {len(canonical)};\n"
        f"pub const alias_count: usize = {len(aliases)};\n",
        encoding="utf-8", newline="\n")

    (out_root / "LICENSE.lucide").write_text(license_text, encoding="utf-8", newline="\n")
    total = sum(sizes.values())
    print(f"{len(canonical)} icons + {len(aliases)} aliases; TVG total {total} bytes, "
          f"min {min(sizes.values())}, avg {total // len(sizes)}, max {max(sizes.values())}",
          file=sys.stderr)


LOOKUP_FNS = r'''const std = @import("std");

/// Exact, case-sensitive lookup by kebab-case id (e.g. "chevron-down").
/// O(log n), allocation-free.
pub fn byName(name: []const u8) ?[]const u8 {
    var lo: usize = 0;
    var hi: usize = entries.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        switch (std.mem.order(u8, entries[mid].name, name)) {
            .eq => return entries[mid].data,
            .lt => lo = mid + 1,
            .gt => hi = mid,
        }
    }
    return null;
}

/// Like `byName` but also accepts snake_case ids ("chevron_down").
/// Allocation-free: normalises into a stack buffer.
pub fn byNameLoose(name: []const u8) ?[]const u8 {
    var buf: [128]u8 = undefined;
    if (name.len > buf.len) return null;
    for (name, 0..) |c, i| buf[i] = if (c == '_') '-' else std.ascii.toLower(c);
    return byName(buf[0..name.len]);
}
'''

CATALOG_FNS = r'''const std = @import("std");

/// Binary search by kebab-case id.
pub fn find(id: []const u8) ?*const Icon {
    var lo: usize = 0;
    var hi: usize = all.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        switch (std.mem.order(u8, all[mid].id, id)) {
            .eq => return &all[mid],
            .lt => lo = mid + 1,
            .gt => hi = mid,
        }
    }
    return null;
}

/// Case-insensitive substring match over id, tags and categories. Allocation-free.
pub fn matches(icon: *const Icon, query: []const u8) bool {
    if (query.len == 0) return true;
    if (containsIgnoreCase(icon.id, query)) return true;
    for (icon.tags) |t| if (containsIgnoreCase(t, query)) return true;
    for (icon.categories) |c| if (containsIgnoreCase(c, query)) return true;
    return false;
}

/// Writes indices (into `all`) of matching icons into `out`; returns the filled prefix.
pub fn search(query: []const u8, out: []u32) []u32 {
    var n: usize = 0;
    for (&all, 0..) |*icon, i| {
        if (n == out.len) break;
        if (matches(icon, query)) {
            out[n] = @intCast(i);
            n += 1;
        }
    }
    return out[0..n];
}

fn containsIgnoreCase(haystack: []const u8, needle: []const u8) bool {
    if (needle.len > haystack.len) return false;
    var i: usize = 0;
    while (i + needle.len <= haystack.len) : (i += 1) {
        if (std.ascii.eqlIgnoreCase(haystack[i .. i + needle.len], needle)) return true;
    }
    return false;
}
'''

GENERATED = ["src/icons.zig", "src/lookup.zig", "src/catalog.zig", "src/upstream.zig", "LICENSE.lucide"]


def tree_digest(root: Path):
    h = {}
    for rel in GENERATED:
        p = root / rel
        h[rel] = p.read_bytes() if p.exists() else None
    tdir = root / "src" / "tvg"
    if tdir.exists():
        for p in sorted(tdir.glob("*.tvg")):
            h[f"src/tvg/{p.name}"] = p.read_bytes()
    return h


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tarball", help="local lucide-static .tgz (integrity is still verified)")
    ap.add_argument("--registry", default=DEFAULT_REGISTRY, help="npm registry base URL (env NPM_REGISTRY)")
    ap.add_argument("--lucide-repo", help="optional lucide git checkout to read categories from")
    ap.add_argument("--out", default=str(ROOT), help="repository root to write into")
    ap.add_argument("--check", action="store_true", help="regenerate into a temp dir and diff against --out")
    args = ap.parse_args()
    out = Path(args.out)
    if not args.check:
        generate(args, out)
        return
    with tempfile.TemporaryDirectory() as tmp:
        generate(args, Path(tmp))
        a, b = tree_digest(out), tree_digest(Path(tmp))
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        if diff:
            print("generated files are out of date:", *diff[:20], sep="\n  ", file=sys.stderr)
            raise SystemExit(1)
        print(f"up to date ({len(b)} files)", file=sys.stderr)


if __name__ == "__main__":
    main()
