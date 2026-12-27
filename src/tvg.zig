//! Pure-Zig, allocation-free TinyVG (v1) inspection and decoding.
//!
//! * `parseHeader` – cheap header read (magic, version, scale, canvas size, palette).
//! * `info`        – full structural validation of the whole command stream.
//! * `walk`        – decode every command into renderer-agnostic path events, so
//!                   SDL3 / OpenGL / WebGPU / canvas backends can draw icons without DVUI.
//!
//! Spec: https://tinyvg.tech/download/specification.pdf (TinyVG 1.0).

const std = @import("std");

pub const magic = [2]u8{ 0x72, 0x56 };
pub const version: u8 = 1;

pub const Error = error{
    InvalidMagic,
    UnsupportedVersion,
    EndOfStream,
    InvalidCoordinateRange,
    UnsupportedColorEncoding,
    InvalidStyle,
    ColorIndexOutOfRange,
    InvalidCommand,
    InvalidInstruction,
    VarUIntOverflow,
    TrailingData,
    MissingEndOfDocument,
};

pub const ColorEncoding = enum(u2) { rgba8888 = 0, rgb565 = 1, rgba_f32 = 2, custom = 3 };
pub const CoordinateRange = enum(u2) { default = 0, reduced = 1, enhanced = 2, _ };

pub const Header = struct {
    version: u8,
    /// Units are stored as fixed point: value = raw / 2^scale.
    scale: u4,
    color_encoding: ColorEncoding,
    coordinate_range: CoordinateRange,
    width: u32,
    height: u32,
    color_count: u32,
    /// Byte offset of the colour table.
    palette_offset: usize,
    /// Byte offset of the first command.
    commands_offset: usize,
};

pub const Color = struct { r: f32, g: f32, b: f32, a: f32 };
pub const Point = struct { x: f32, y: f32 };
pub const Rect = struct { min: Point, max: Point };

pub const Command = enum(u6) {
    end_of_document = 0,
    fill_polygon = 1,
    fill_rectangles = 2,
    fill_path = 3,
    draw_lines = 4,
    draw_line_loop = 5,
    draw_line_strip = 6,
    draw_line_path = 7,
    outline_fill_polygon = 8,
    outline_fill_rectangles = 9,
    outline_fill_path = 10,
    _,

    pub fn fills(c: Command) bool {
        return switch (c) {
            .fill_polygon, .fill_rectangles, .fill_path, .outline_fill_polygon, .outline_fill_rectangles, .outline_fill_path => true,
            else => false,
        };
    }
    pub fn strokes(c: Command) bool {
        return switch (c) {
            .draw_lines, .draw_line_loop, .draw_line_strip, .draw_line_path, .outline_fill_polygon, .outline_fill_rectangles, .outline_fill_path => true,
            else => false,
        };
    }
};

pub const Style = union(enum) {
    flat: u32,
    linear: Gradient,
    radial: Gradient,
    pub const Gradient = struct { p0: Point, p1: Point, color0: u32, color1: u32 };
};

/// One drawing command header, reported before its geometry.
pub const CommandInfo = struct {
    command: Command,
    /// Fill style (fill commands) or line style (stroke-only commands).
    primary: Style,
    /// Line style of outline-fill commands.
    secondary: ?Style = null,
    line_width: ?f32 = null,
};

pub const Element = union(enum) {
    line: Point,
    horizontal: f32,
    vertical: f32,
    cubic: struct { c0: Point, c1: Point, p1: Point },
    arc_circle: struct { large_arc: bool, sweep: bool, radius: f32, p1: Point },
    arc_ellipse: struct { large_arc: bool, sweep: bool, rx: f32, ry: f32, rotation: f32, p1: Point },
    close,
    quadratic: struct { c: Point, p1: Point },
};

pub const Info = struct {
    header: Header,
    command_count: u32 = 0,
    segment_count: u32 = 0,
    element_count: u32 = 0,
    /// Bounding box of every encoded point (incl. control points), or null if no geometry.
    bounds: ?Rect = null,
};

const Reader = struct {
    bytes: []const u8,
    pos: usize,
    header: Header = undefined,

    fn byte(r: *Reader) Error!u8 {
        if (r.pos >= r.bytes.len) return error.EndOfStream;
        defer r.pos += 1;
        return r.bytes[r.pos];
    }
    fn take(r: *Reader, n: usize) Error![]const u8 {
        if (r.bytes.len - r.pos < n) return error.EndOfStream;
        defer r.pos += n;
        return r.bytes[r.pos..][0..n];
    }
    fn varUInt(r: *Reader) Error!u32 {
        var result: u32 = 0;
        var i: u5 = 0;
        while (i < 5) : (i += 1) {
            const b = try r.byte();
            const bits: u32 = b & 0x7f;
            if (i == 4 and bits > 0x0f) return error.VarUIntOverflow;
            result |= bits << (i * 7);
            if (b & 0x80 == 0) return result;
        }
        return error.VarUIntOverflow;
    }
    fn unit(r: *Reader) Error!f32 {
        const raw: i32 = switch (r.header.coordinate_range) {
            .default => std.mem.readInt(i16, (try r.take(2))[0..2], .little),
            .reduced => @as(i8, @bitCast(try r.byte())),
            .enhanced => std.mem.readInt(i32, (try r.take(4))[0..4], .little),
            _ => return error.InvalidCoordinateRange,
        };
        return @as(f32, @floatFromInt(raw)) / @as(f32, @floatFromInt(@as(u32, 1) << r.header.scale));
    }
    fn point(r: *Reader) Error!Point {
        return .{ .x = try r.unit(), .y = try r.unit() };
    }
    fn style(r: *Reader, kind: u2) Error!Style {
        switch (kind) {
            0 => return .{ .flat = try r.colorIndex() },
            1, 2 => {
                const g: Style.Gradient = .{ .p0 = try r.point(), .p1 = try r.point(), .color0 = try r.colorIndex(), .color1 = try r.colorIndex() };
                return if (kind == 1) .{ .linear = g } else .{ .radial = g };
            },
            3 => return error.InvalidStyle,
        }
    }
    fn colorIndex(r: *Reader) Error!u32 {
        const i = try r.varUInt();
        if (i >= r.header.color_count) return error.ColorIndexOutOfRange;
        return i;
    }
};

/// Reads and validates the TinyVG header (magic, version, ranges, colour table size).
pub fn parseHeader(bytes: []const u8) Error!Header {
    var r: Reader = .{ .bytes = bytes, .pos = 0 };
    const m = try r.take(2);
    if (m[0] != magic[0] or m[1] != magic[1]) return error.InvalidMagic;
    const ver = try r.byte();
    if (ver != version) return error.UnsupportedVersion;
    const packed_byte = try r.byte();
    const range: CoordinateRange = @fromBackingInt(@intCast(@as(u2, @truncate(packed_byte >> 6))));
    const width: u32, const height: u32 = switch (range) {
        .default => .{ std.mem.readInt(u16, (try r.take(2))[0..2], .little), std.mem.readInt(u16, (try r.take(2))[0..2], .little) },
        .reduced => .{ try r.byte(), try r.byte() },
        .enhanced => .{ std.mem.readInt(u32, (try r.take(4))[0..4], .little), std.mem.readInt(u32, (try r.take(4))[0..4], .little) },
        _ => return error.InvalidCoordinateRange,
    };
    const enc: ColorEncoding = @fromBackingInt(@intCast(@as(u2, @truncate(packed_byte >> 4))));
    const count = try r.varUInt();
    const palette_offset = r.pos;
    const color_size: usize = switch (enc) {
        .rgba8888 => 4,
        .rgb565 => 2,
        .rgba_f32 => 16,
        .custom => return error.UnsupportedColorEncoding,
    };
    _ = try r.take(color_size * count);
    return .{
        .version = ver,
        .scale = @truncate(packed_byte),
        .color_encoding = enc,
        .coordinate_range = range,
        .width = width,
        .height = height,
        .color_count = count,
        .palette_offset = palette_offset,
        .commands_offset = r.pos,
    };
}

/// Returns palette entry `index` as normalised RGBA.
pub fn color(bytes: []const u8, header: Header, index: u32) Error!Color {
    if (index >= header.color_count) return error.ColorIndexOutOfRange;
    switch (header.color_encoding) {
        .rgba8888 => {
            const c = bytes[header.palette_offset + 4 * index ..][0..4];
            return .{ .r = n8(c[0]), .g = n8(c[1]), .b = n8(c[2]), .a = n8(c[3]) };
        },
        .rgb565 => {
            const v = std.mem.readInt(u16, bytes[header.palette_offset + 2 * index ..][0..2], .little);
            return .{
                .r = @as(f32, @floatFromInt(v & 0x1f)) / 31.0,
                .g = @as(f32, @floatFromInt((v >> 5) & 0x3f)) / 63.0,
                .b = @as(f32, @floatFromInt(v >> 11)) / 31.0,
                .a = 1,
            };
        },
        .rgba_f32 => {
            const c = bytes[header.palette_offset + 16 * index ..][0..16];
            return .{
                .r = @bitCast(std.mem.readInt(u32, c[0..4], .little)),
                .g = @bitCast(std.mem.readInt(u32, c[4..8], .little)),
                .b = @bitCast(std.mem.readInt(u32, c[8..12], .little)),
                .a = @bitCast(std.mem.readInt(u32, c[12..16], .little)),
            };
        },
        .custom => return error.UnsupportedColorEncoding,
    }
}

fn n8(v: u8) f32 {
    return @as(f32, @floatFromInt(v)) / 255.0;
}

/// Validates the complete document (every command, style, path element, colour index,
/// end-of-document marker, no trailing bytes) and returns statistics + bounds.
pub fn info(bytes: []const u8) Error!Info {
    return walk(bytes, NullVisitor{});
}

const NullVisitor = struct {};

/// Decodes the document, invoking optional visitor callbacks (all may be omitted):
///   `fn command(self, CommandInfo) void`
///   `fn segmentStart(self, Point) void`
///   `fn element(self, Element, line_width: ?f32) void`
///   `fn commandEnd(self) void`
/// Every geometric command is reported as path events (polygons/rectangles/lines are
/// expressed as segments of `line`/`close` elements), so a backend only needs to
/// implement path filling and stroking. `visitor` may be a value or a pointer.
pub fn walk(bytes: []const u8, visitor: anytype) Error!Info {
    var r: Reader = .{ .bytes = bytes, .pos = 0 };
    r.header = try parseHeader(bytes);
    r.pos = r.header.commands_offset;
    var w: Walker(@TypeOf(visitor)) = .{ .r = &r, .v = visitor, .info = .{ .header = r.header } };
    while (true) {
        const b = try r.byte();
        const cmd: Command = @fromBackingInt(@intCast(@as(u6, @truncate(b))));
        const prim_kind: u2 = @truncate(b >> 6);
        if (cmd == .end_of_document) break;
        w.info.command_count += 1;
        switch (cmd) {
            .fill_polygon, .fill_rectangles, .fill_path => {
                const count = try r.varUInt() + 1;
                const prim = try r.style(prim_kind);
                w.emitCommand(.{ .command = cmd, .primary = prim });
                try w.geometry(cmd, count);
            },
            .draw_lines, .draw_line_loop, .draw_line_strip, .draw_line_path => {
                const count = try r.varUInt() + 1;
                const prim = try r.style(prim_kind);
                const lw = try r.unit();
                w.emitCommand(.{ .command = cmd, .primary = prim, .line_width = lw });
                try w.geometry(cmd, count);
            },
            .outline_fill_polygon, .outline_fill_rectangles, .outline_fill_path => {
                const packed_byte = try r.byte();
                const count: u32 = @as(u32, packed_byte & 0x3f) + 1;
                const prim = try r.style(prim_kind);
                const sec = try r.style(@truncate(packed_byte >> 6));
                const lw = try r.unit();
                w.emitCommand(.{ .command = cmd, .primary = prim, .secondary = sec, .line_width = lw });
                try w.geometry(cmd, count);
            },
            else => return error.InvalidCommand,
        }
        if (@hasDecl(Base(@TypeOf(visitor)), "commandEnd")) w.v.commandEnd();
    }
    if (r.pos != bytes.len) return error.TrailingData;
    return w.info;
}

fn Base(comptime V: type) type {
    return switch (@typeInfo(V)) {
        .pointer => |p| p.child,
        else => V,
    };
}

fn Walker(comptime V: type) type {
    const B = Base(V);
    return struct {
        r: *Reader,
        v: V,
        info: Info,
        const Self = @This();

        fn emitCommand(s: *Self, ci: CommandInfo) void {
            if (@hasDecl(B, "command")) s.v.command(ci);
        }
        fn grow(s: *Self, p: Point) void {
            if (s.info.bounds) |*b| {
                b.min = .{ .x = @min(b.min.x, p.x), .y = @min(b.min.y, p.y) };
                b.max = .{ .x = @max(b.max.x, p.x), .y = @max(b.max.y, p.y) };
            } else s.info.bounds = .{ .min = p, .max = p };
        }
        fn start(s: *Self, p: Point) void {
            s.grow(p);
            s.info.segment_count += 1;
            if (@hasDecl(B, "segmentStart")) s.v.segmentStart(p);
        }
        fn elem(s: *Self, e: Element, lw: ?f32) void {
            s.info.element_count += 1;
            if (@hasDecl(B, "element")) s.v.element(e, lw);
        }
        fn geometry(s: *Self, cmd: Command, count: u32) Error!void {
            const r = s.r;
            switch (cmd) {
                .fill_polygon, .outline_fill_polygon, .draw_line_loop, .draw_line_strip => {
                    s.start(try r.point());
                    var i: u32 = 1;
                    while (i < count) : (i += 1) {
                        const p = try r.point();
                        s.grow(p);
                        s.elem(.{ .line = p }, null);
                    }
                    if (cmd != .draw_line_strip) s.elem(.close, null);
                },
                .fill_rectangles, .outline_fill_rectangles => {
                    var i: u32 = 0;
                    while (i < count) : (i += 1) {
                        const p = try r.point();
                        const sz = try r.point();
                        const q: Point = .{ .x = p.x + sz.x, .y = p.y + sz.y };
                        s.start(p);
                        s.grow(q);
                        s.elem(.{ .horizontal = q.x }, null);
                        s.elem(.{ .vertical = q.y }, null);
                        s.elem(.{ .horizontal = p.x }, null);
                        s.elem(.close, null);
                    }
                },
                .draw_lines => {
                    var i: u32 = 0;
                    while (i < count) : (i += 1) {
                        s.start(try r.point());
                        const p = try r.point();
                        s.grow(p);
                        s.elem(.{ .line = p }, null);
                    }
                },
                .fill_path, .draw_line_path, .outline_fill_path => try s.path(count),
                else => unreachable,
            }
        }
        fn path(s: *Self, segment_count: u32) Error!void {
            const r = s.r;
            // Segment lengths precede all segment data; re-read them lazily from a
            // second cursor so no allocation is needed for arbitrary segment counts.
            var lens: Reader = r.*;
            var i: u32 = 0;
            while (i < segment_count) : (i += 1) _ = try r.varUInt();
            i = 0;
            while (i < segment_count) : (i += 1) {
                const n = try lens.varUInt() + 1;
                var cur = try r.point();
                s.start(cur);
                const seg_start = cur;
                var k: u32 = 0;
                while (k < n) : (k += 1) {
                    const tag = try r.byte();
                    const lw: ?f32 = if (tag & 0x10 != 0) try r.unit() else null;
                    const e: Element = switch (@as(u3, @truncate(tag))) {
                        0 => .{ .line = try r.point() },
                        1 => .{ .horizontal = try r.unit() },
                        2 => .{ .vertical = try r.unit() },
                        3 => .{ .cubic = .{ .c0 = try r.point(), .c1 = try r.point(), .p1 = try r.point() } },
                        4 => blk: {
                            const f = try r.byte();
                            break :blk .{ .arc_circle = .{ .large_arc = f & 1 != 0, .sweep = f & 2 != 0, .radius = try r.unit(), .p1 = try r.point() } };
                        },
                        5 => blk: {
                            const f = try r.byte();
                            break :blk .{ .arc_ellipse = .{ .large_arc = f & 1 != 0, .sweep = f & 2 != 0, .rx = try r.unit(), .ry = try r.unit(), .rotation = try r.unit(), .p1 = try r.point() } };
                        },
                        6 => .close,
                        7 => .{ .quadratic = .{ .c = try r.point(), .p1 = try r.point() } },
                    };
                    switch (e) {
                        .line => |p| cur = p,
                        .horizontal => |x| cur.x = x,
                        .vertical => |y| cur.y = y,
                        .cubic => |c| {
                            s.grow(c.c0);
                            s.grow(c.c1);
                            cur = c.p1;
                        },
                        .arc_circle => |a| cur = a.p1,
                        .arc_ellipse => |a| cur = a.p1,
                        .close => cur = seg_start,
                        .quadratic => |q| {
                            s.grow(q.c);
                            cur = q.p1;
                        },
                    }
                    s.grow(cur);
                    s.elem(e, lw);
                }
            }
        }
    };
}

// ------------------------------------------------------------------------ tests
const testing = std.testing;

// 24x24, scale 8, 1 colour, draw_line_path with one segment: M(1,2) L(3,4) H5 V6 Z
const sample = [_]u8{
    0x72, 0x56, 0x01, 0x08, 24, 0, 24, 0, 0x01, 0, 0, 0, 255,
    0x07, 0x00, 0x00, 0x00, 0x02, // cmd 7, 1 segment, flat colour 0, width 2.0
    0x03, // 4 elements
    0x00, 0x01, 0x00, 0x02, // start (1,2)
    0x00, 0x00, 0x03, 0x00, 0x04, // line (3,4)
    0x01, 0x00, 0x05, // horizontal 5
    0x02, 0x00, 0x06, // vertical 6
    0x06, // close
    0x00, // end of document
};

test "parseHeader reads canvas, scale and palette" {
    const h = try parseHeader(&sample);
    try testing.expectEqual(@as(u32, 24), h.width);
    try testing.expectEqual(@as(u32, 24), h.height);
    try testing.expectEqual(@as(u4, 8), h.scale);
    try testing.expectEqual(ColorEncoding.rgba8888, h.color_encoding);
    try testing.expectEqual(@as(u32, 1), h.color_count);
    const c = try color(&sample, h, 0);
    try testing.expectEqual(@as(f32, 1), c.a);
    try testing.expectError(error.ColorIndexOutOfRange, color(&sample, h, 1));
}

test "walk decodes the sample path" {
    const Rec = struct {
        n_cmd: u32 = 0,
        n_el: u32 = 0,
        start: Point = undefined,
        last: ?Element = null,
        width: ?f32 = null,
        pub fn command(self: *@This(), ci: CommandInfo) void {
            self.n_cmd += 1;
            self.width = ci.line_width;
        }
        pub fn segmentStart(self: *@This(), p: Point) void {
            self.start = p;
        }
        pub fn element(self: *@This(), e: Element, lw: ?f32) void {
            _ = lw;
            self.n_el += 1;
            self.last = e;
        }
    };
    var rec: Rec = .{};
    const inf = try walk(&sample, &rec);
    try testing.expectEqual(@as(u32, 1), rec.n_cmd);
    try testing.expectEqual(@as(u32, 4), rec.n_el);
    try testing.expectEqual(@as(f32, 2), rec.width.?);
    try testing.expectEqual(Point{ .x = 1, .y = 2 }, rec.start);
    try testing.expect(rec.last.? == .close);
    try testing.expectEqual(Point{ .x = 1, .y = 2 }, inf.bounds.?.min);
    try testing.expectEqual(Point{ .x = 5, .y = 6 }, inf.bounds.?.max);
}

test "malformed documents are rejected" {
    try testing.expectError(error.InvalidMagic, parseHeader(&[_]u8{ 0x00, 0x56, 1, 8, 24, 0, 24, 0, 0 }));
    try testing.expectError(error.UnsupportedVersion, parseHeader(&[_]u8{ 0x72, 0x56, 2, 8, 24, 0, 24, 0, 0 }));
    try testing.expectError(error.EndOfStream, parseHeader(sample[0..5]));
    try testing.expectError(error.EndOfStream, info(sample[0 .. sample.len - 1]));
    var trailing = sample ++ [_]u8{0};
    try testing.expectError(error.TrailingData, info(&trailing));
    var bad_cmd = sample;
    bad_cmd[13] = 0x3f;
    try testing.expectError(error.InvalidCommand, info(&bad_cmd));
    var bad_color = sample;
    bad_color[15] = 5;
    try testing.expectError(error.ColorIndexOutOfRange, info(&bad_color));
}

test "every byte-prefix of a valid document fails cleanly" {
    var i: usize = 0;
    while (i < sample.len) : (i += 1) {
        if (info(sample[0..i])) |_| return error.TestUnexpectedResult else |_| {}
    }
}
