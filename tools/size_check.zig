//! zig build size-check: compares the two probe executables.
const std = @import("std");

pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    if (args.len != 3) return error.Usage;
    const cwd = std.Io.Dir.cwd();
    const one = (try cwd.statFile(init.io, args[1], .{})).size;
    const all = (try cwd.statFile(init.io, args[2], .{})).size;
    std.debug.print(
        \\zlucide size-check (ReleaseSmall, stripped)
        \\  1 icon  (lucide.icons.search)   : {d:>9} bytes
        \\  lookup  (lucide.lookup.byName)  : {d:>9} bytes
        \\  ratio                           : {d:.1}x
        \\
    , .{ one, all, @as(f64, @floatFromInt(all)) / @as(f64, @floatFromInt(one)) });
    // The full table is ~340 KB of TVG + names; a single icon is ~100 bytes.
    if (all < one + 300 * 1024) {
        std.debug.print("FAIL: lookup binary is not substantially larger; tree-shaking broken?\n", .{});
        return error.TreeShakingFailed;
    }
    std.debug.print("OK: unreferenced icons are not embedded\n", .{});
}
