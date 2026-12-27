//! zlucide – Lucide icons as TinyVG for Zig. Renderer-agnostic, zero dependencies.
//!
//!   const lucide = @import("zlucide");
//!   const bytes = lucide.icons.search;              // only this icon is embedded
//!   const any = lucide.lookup.byName("chevron-down"); // opt-in: embeds all icons
//!
//! All APIs are allocation-free and return static `[]const u8` slices.

/// One `pub const` per icon (TinyVG bytes). Tree-shaken: unreferenced icons are never embedded.
pub const icons = @import("icons.zig");
/// Opt-in name -> bytes table. Referencing it embeds every icon.
pub const lookup = @import("lookup.zig");
/// Opt-in metadata (ids, tags, categories). Contains no icon bytes.
pub const catalog = @import("catalog.zig");
/// Pure-Zig TinyVG header parser, validator and path decoder.
pub const tvg = @import("tvg.zig");
/// Pinned upstream package, version and integrity.
pub const upstream = @import("upstream.zig");

/// Canvas size of every Lucide icon.
pub const canvas_size: u32 = 24;
/// Stroke width encoded in every icon (Lucide default).
pub const stroke_width: f32 = 2.0;

test {
    _ = tvg;
    _ = @import("tests.zig");
}
