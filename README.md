# zlucide

[Lucide](https://lucide.dev) icons for **Zig 0.17.1** as compact **TinyVG** blobs. The package is renderer-agnostic, has zero dependencies, and is tree-shaken at compile time.

- **2,199 icons + 325 deprecated aliases** (2,524 names) from `lucide-static@1.94.0`.
- **One `pub const` per icon.** Only the icons you reference end up in your binary.
- **TinyVG v1**, 24×24 canvas, stroke width 2. Each icon averages 155 bytes (range 27–541 bytes; 342 KB for the full set).
- **No UI framework dependency.** DVUI, SDL3, OpenGL, WebGPU, or a custom renderer can consume the bytes. `zlucide.tvg` decodes them into path events without DVUI.
- **Allocation-free API.** Every function returns static slices or writes into buffers that you provide.

## Install

```sh
zig fetch --save <url-or-path-to-zlucide.tar.gz>
```

`build.zig`:

```zig
const zlucide = b.dependency("zlucide", .{ .target = target, .optimize = optimize });
exe.root_module.addImport("zlucide", zlucide.module("zlucide"));
```

Consumers only need Zig. Python is required only to regenerate the assets.

## Usage

```zig
const lucide = @import("zlucide");

// Tree-shaken: only search.tvg is linked into the binary.
const bytes: []const u8 = lucide.icons.search;

// Identifiers are snake_case. Zig keywords and primitive names are quoted.
_ = lucide.icons.chevron_down;
_ = lucide.icons.@"type";

// Opt-in dynamic lookup for pickers, JSON-driven menus, etc. (embeds ALL icons).
if (lucide.lookup.byName("chevron-down")) |icon| { _ = icon; }
_ = lucide.lookup.byNameLoose("Chevron_Down"); // also accepts snake_case / any case

// Opt-in metadata (ids, tags, alias info). Contains no icon bytes.
var buf: [64]u32 = undefined;
for (lucide.catalog.search("arrow", &buf)) |i| {
    const meta = lucide.catalog.all[i];
    _ = meta.id; _ = meta.tags; _ = meta.alias_of;
}
```

### DVUI (in your app, not in zlucide)

```zig
dvui.icon(@src(), "search", lucide.icons.search,
    .{ .stroke_color = fg, .fill_color = fg },
    .{ .min_size_content = .{ .w = 16, .h = 16 } });
```

Most icons contain only strokes. A few, such as dots and pins, also use a filled outline (`fill="currentColor"` upstream). Set both colours. The embedded palette contains one opaque black entry that represents `currentColor`.

### Generic renderers (SDL3 / OpenGL / WebGPU / canvas)

```zig
const Builder = struct {
    pub fn command(self: *Builder, ci: lucide.tvg.CommandInfo) void { ... }   // fill? stroke? width
    pub fn segmentStart(self: *Builder, p: lucide.tvg.Point) void { ... }     // move_to
    pub fn element(self: *Builder, e: lucide.tvg.Element, lw: ?f32) void { ... } // line/cubic/close/...
    pub fn commandEnd(self: *Builder) void { ... }                            // flush
};
var b: Builder = .{};
const info = try lucide.tvg.walk(lucide.icons.search, &b); // also validates the full document
```

`tvg.parseHeader` provides a cheap header read with canvas size, scale, and palette. `tvg.info` validates the entire stream and returns counts and bounds. `zig build inspect -- search` prints an SVG path for any icon by using this API (see `examples/inspect.zig`).

Lucide uses round caps and joins (`stroke-linecap/linejoin="round"`). TinyVG has no cap or join field, so stroke with round caps and joins.

## Encoding

`tools/generate.py` uses only the Python standard library:

1. It downloads the pinned `lucide-static@1.94.0` tarball from npm or reads it with `--tarball`, then verifies the pinned **sha512 integrity**.
2. It parses each SVG (`path` with every command including arcs, `circle`, `ellipse`, `rect` with `rx`/`ry`, `line`, `polyline`, `polygon`). Unsupported attributes or elements fail generation instead of being dropped silently.
3. It writes TinyVG with scale 2⁻⁸ (1/256 px), the default coordinate range, and RGBA8888. Stroke-only shapes become a single `draw_line_path`, and filled shapes become `outline_fill_path`. **Arcs, circles, and rounded corners become cubic Béziers.** The output uses only the line, horizontal, vertical, cubic, and close instructions, so arc sweep conventions cannot differ between TinyVG decoders. The quarter-arc error is about 0.03 % of the radius.
4. It maps deprecated aliases (icons that are byte-identical upstream) to `pub const alias = canonical;`, so aliases add no bytes.
5. It writes `src/icons.zig`, `src/lookup.zig`, `src/catalog.zig`, `src/upstream.zig`, and `LICENSE.lucide`. The output is sorted, has no timestamps, and is byte-reproducible. `--check` fails if the committed output differs.

npm packages do not include Lucide's **categories**, so `catalog.has_categories == false` and `categories` is empty. Run `--lucide-repo <lucide git checkout>` to fill categories from `icons/*.json`. Tags are always included.

## Verification

| Check | Command | Result |
|---|---|---|
| Unit + asset tests (13) | `zig build test` | pass |
| Same, release | `zig build test -Doptimize=ReleaseSafe` (also ReleaseFast/Small) | pass |
| Tree-shaking | `zig build size-check` | see below |
| Visual fidelity vs. original SVG (dev only, needs cairosvg + Pillow) | `python tools/verify_render.py --tarball …` | 2,199/2,199 icons, 0 differing pixels at 96 px |
| Generated output reproducible | `python tools/generate.py --check` | up to date |

The tests check every icon for magic `72 56`, version 1, a 24×24 header, and a full TinyVG walk with no trailing bytes and valid colour indices. They also confirm that all geometry, including control points, stays inside the 24×24 canvas. `refAllDecls(icons)` compiles all 2,524 declarations, including the keyword-escaped `@"type"`. Further tests check that reflection over `icons`, `lookup`, and `catalog` describes the same set, that aliases point to identical bytes, that lookup order is sorted, and that malformed or truncated documents are rejected.

### Binary size (Linux x86_64, ReleaseSmall, stripped)

| Program | Size |
|---|---|
| uses `lucide.icons.search` | **4,912 bytes** |
| uses `lucide.lookup.byName` | **459,568 bytes** (93.6×) |

A byte-level scan of the one-icon binary finds `search.tvg` and **none of the other 2,198 icons**. All 2,199 are present in the lookup binary.

## License

- Package code: MIT (`LICENSE`).
- Icons: ISC, © Lucide Icons and Contributors (`LICENSE.lucide`, copied verbatim from the pinned upstream package). Redistributions must keep the ISC notice.
