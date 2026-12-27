//! zig build inspect -- <icon-name> [more names...]
//! Shows how a non-DVUI renderer consumes zlucide: decode TinyVG into path events
//! (here printed as an SVG path string you can paste into any SVG viewer).
const std = @import("std");
const lucide = @import("zlucide");

const SvgPrinter = struct {
    pub fn command(_: *SvgPrinter, ci: lucide.tvg.CommandInfo) void {
        std.debug.print("  command {s} line_width={?d}\n    d=\"", .{ @tagName(ci.command), ci.line_width });
    }
    pub fn segmentStart(_: *SvgPrinter, p: lucide.tvg.Point) void {
        std.debug.print("M{d} {d}", .{ p.x, p.y });
    }
    pub fn element(_: *SvgPrinter, e: lucide.tvg.Element, _: ?f32) void {
        switch (e) {
            .line => |p| std.debug.print("L{d} {d}", .{ p.x, p.y }),
            .horizontal => |x| std.debug.print("H{d}", .{x}),
            .vertical => |y| std.debug.print("V{d}", .{y}),
            .cubic => |c| std.debug.print("C{d} {d} {d} {d} {d} {d}", .{ c.c0.x, c.c0.y, c.c1.x, c.c1.y, c.p1.x, c.p1.y }),
            .quadratic => |q| std.debug.print("Q{d} {d} {d} {d}", .{ q.c.x, q.c.y, q.p1.x, q.p1.y }),
            .arc_circle => |a| std.debug.print("A{d} {d} 0 {d} {d} {d} {d}", .{ a.radius, a.radius, @intFromBool(a.large_arc), @intFromBool(!a.sweep), a.p1.x, a.p1.y }),
            .arc_ellipse => |a| std.debug.print("A{d} {d} {d} {d} {d} {d} {d}", .{ a.rx, a.ry, a.rotation, @intFromBool(a.large_arc), @intFromBool(!a.sweep), a.p1.x, a.p1.y }),
            .close => std.debug.print("Z", .{}),
        }
    }
    pub fn commandEnd(_: *SvgPrinter) void {
        std.debug.print("\"\n", .{});
    }
};

pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    if (args.len < 2) {
        std.debug.print("usage: zlucide-inspect <icon-name>...   ({d} icons, lucide {s})\n", .{ lucide.lookup.count, lucide.upstream.version });
        return;
    }
    for (args[1..]) |name| {
        const bytes = lucide.lookup.byNameLoose(name) orelse {
            std.debug.print("{s}: not found\n", .{name});
            continue;
        };
        const meta = lucide.catalog.find(name);
        const info = try lucide.tvg.info(bytes);
        std.debug.print("{s}: {d} bytes, {d}x{d}, scale 2^-{d}, {d} command(s), {d} segment(s), {d} element(s)\n", .{
            name,               bytes.len,          info.header.width,  info.header.height, info.header.scale,
            info.command_count, info.segment_count, info.element_count,
        });
        if (meta) |m| {
            if (m.alias_of) |a| std.debug.print("  alias of {s}\n", .{a});
            std.debug.print("  zig: lucide.icons.{s}   tags: {d}\n", .{ m.zig_name, m.tags.len });
        }
        var p: SvgPrinter = .{};
        _ = try lucide.tvg.walk(bytes, &p);
    }
}
