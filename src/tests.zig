//! Package-wide tests over the generated assets.
const std = @import("std");
const testing = std.testing;
const icons = @import("icons.zig");
const lookup = @import("lookup.zig");
const catalog = @import("catalog.zig");
const tvg = @import("tvg.zig");
const upstream = @import("upstream.zig");

test "every icon declaration compiles (keywords/primitives escaped)" {
    @setEvalBranchQuota(100_000);
    testing.refAllDecls(icons);
}

test "every icon is valid TinyVG with a 24x24 canvas" {
    var total: usize = 0;
    for (lookup.entries) |e| {
        try testing.expect(e.data.len > 12);
        try testing.expectEqual(@as(u8, 0x72), e.data[0]);
        try testing.expectEqual(@as(u8, 0x56), e.data[1]);
        try testing.expectEqual(@as(u8, 1), e.data[2]);
        const inf = tvg.info(e.data) catch |err| {
            std.debug.print("icon {s}: {s}\n", .{ e.name, @errorName(err) });
            return err;
        };
        try testing.expectEqual(@as(u32, 24), inf.header.width);
        try testing.expectEqual(@as(u32, 24), inf.header.height);
        try testing.expect(inf.command_count >= 1);
        try testing.expect(inf.element_count >= 1);
        // All geometry (incl. Bezier control points) lies on the 24x24 canvas.
        const b = inf.bounds.?;
        if (b.min.x < -0.01 or b.min.y < -0.01 or b.max.x > 24.01 or b.max.y > 24.01) {
            std.debug.print("icon {s} out of canvas: {any}\n", .{ e.name, b });
            return error.TestUnexpectedResult;
        }
        total += e.data.len;
    }
    try testing.expect(total > 0);
}

fn kebab(comptime zig_name: []const u8) []const u8 {
    comptime {
        var buf: [zig_name.len]u8 = undefined;
        for (zig_name, 0..) |c, i| buf[i] = if (c == '_') '-' else c;
        const out = buf;
        return &out;
    }
}

const DeclEntry = struct { kebab: []const u8, data: []const u8 };

/// Built entirely at comptime from reflection over `icons` -> static data, no unrolled code.
const decl_table = blk: {
    @setEvalBranchQuota(10_000_000);
    const decls = std.meta.declarations(icons);
    var arr: [decls.len]DeclEntry = undefined;
    for (decls, 0..) |d, i| arr[i] = .{ .kebab = kebab(d), .data = @field(icons, d) };
    const final = arr;
    break :blk final;
};

test "icons decls, lookup table and catalog describe the same set" {
    try testing.expectEqual(lookup.count, decl_table.len);
    try testing.expectEqual(lookup.entries.len, decl_table.len);
    try testing.expectEqual(catalog.all.len, decl_table.len);
    try testing.expectEqual(upstream.canonical_count + upstream.alias_count, decl_table.len);
    for (decl_table) |d| {
        const by_name = lookup.byName(d.kebab) orelse {
            std.debug.print("missing in lookup: {s}\n", .{d.kebab});
            return error.TestUnexpectedResult;
        };
        try testing.expectEqual(d.data.ptr, by_name.ptr);
        try testing.expect(catalog.find(d.kebab) != null);
    }
}

test "lookup is sorted, exact and allocation-free" {
    for (lookup.entries[1..], 0..) |e, i| {
        try testing.expect(std.mem.order(u8, lookup.entries[i].name, e.name) == .lt);
    }
    try testing.expectEqual(icons.search.ptr, lookup.byName("search").?.ptr);
    try testing.expectEqual(icons.chevron_down.ptr, lookup.byName("chevron-down").?.ptr);
    try testing.expectEqual(icons.chevron_down.ptr, lookup.byNameLoose("Chevron_Down").?.ptr);
    try testing.expect(lookup.byName("") == null);
    try testing.expect(lookup.byName("chevron_down") == null);
    try testing.expect(lookup.byName("does-not-exist") == null);
    try testing.expect(lookup.byName(lookup.entries[0].name) != null);
    try testing.expect(lookup.byName(lookup.entries[lookup.entries.len - 1].name) != null);
}

test "keyword-named icons are reachable" {
    try testing.expect(icons.type.len > 0);
    try testing.expectEqual(icons.type.ptr, lookup.byName("type").?.ptr);
}

test "aliases share bytes with their canonical icon" {
    var aliases: usize = 0;
    for (&catalog.all) |*ic| {
        if (ic.alias_of) |canon| {
            aliases += 1;
            try testing.expectEqual(lookup.byName(canon).?.ptr, lookup.byName(ic.id).?.ptr);
            try testing.expect(catalog.find(canon).?.alias_of == null);
        }
    }
    try testing.expectEqual(upstream.alias_count, aliases);
}

test "catalog search and metadata" {
    try testing.expectEqualStrings(upstream.version, catalog.lucide_version);
    const s = catalog.find("search").?;
    try testing.expectEqualStrings("search", s.zig_name);
    try testing.expect(s.tags.len > 0);
    try testing.expectEqual(@as(usize, lookup.byName("search").?.len), s.tvg_size);
    var buf: [16]u32 = undefined;
    const hits = catalog.search("magnifying", &buf);
    try testing.expect(hits.len > 0);
    var found_search = false;
    for (hits) |i| {
        try testing.expect(catalog.matches(&catalog.all[i], "MAGNIFYING"));
        if (std.mem.eql(u8, catalog.all[i].id, "search")) found_search = true;
    }
    try testing.expect(found_search or hits.len == buf.len);
    try testing.expectEqual(@as(usize, 0), catalog.search("zzzz-no-such-icon-zzzz", &buf).len);
}

test "decoder emits renderer-agnostic path events for an icon" {
    const Counter = struct {
        segments: u32 = 0,
        cubics: u32 = 0,
        lines: u32 = 0,
        pub fn segmentStart(self: *@This(), _: tvg.Point) void {
            self.segments += 1;
        }
        pub fn element(self: *@This(), e: tvg.Element, _: ?f32) void {
            switch (e) {
                .cubic => self.cubics += 1,
                .line, .horizontal, .vertical => self.lines += 1,
                else => {},
            }
        }
    };
    var c: Counter = .{};
    _ = try tvg.walk(icons.search, &c);
    // search = handle line + circle (4 cubic quarter arcs)
    try testing.expectEqual(@as(u32, 2), c.segments);
    try testing.expectEqual(@as(u32, 4), c.cubics);
    try testing.expectEqual(@as(u32, 1), c.lines);
}
