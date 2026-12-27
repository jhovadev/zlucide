const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    // Public module consumed via `b.dependency("zlucide", .{}).module("zlucide")`.
    const mod = b.addModule("zlucide", .{
        .root_source_file = b.path("src/root.zig"),
        .target = target,
        .optimize = optimize,
    });

    // zig build test [-Doptimize=ReleaseSafe]
    const tests = b.addTest(.{ .root_module = mod });
    const run_tests = b.addRunArtifact(tests);
    const test_step = b.step("test", "Run all zlucide tests");
    test_step.dependOn(&run_tests.step);

    // zig build inspect -- <icon-name>
    const inspect = b.addExecutable(.{
        .name = "zlucide-inspect",
        .root_module = b.createModule(.{
            .root_source_file = b.path("examples/inspect.zig"),
            .target = target,
            .optimize = optimize,
            .imports = &.{.{ .name = "zlucide", .module = mod }},
        }),
    });
    const run_inspect = b.addRunArtifact(inspect);
    run_inspect.addPassthruArgs();
    b.step("inspect", "Print TinyVG info + SVG path for an icon: zig build inspect -- search").dependOn(&run_inspect.step);

    // zig build size-check: tree-shaking proof (always ReleaseSmall + stripped).
    const size_opt: std.builtin.OptimizeMode = .ReleaseSmall;
    const size_mod = b.createModule(.{
        .root_source_file = b.path("src/root.zig"),
        .target = target,
        .optimize = size_opt,
    });
    const one = sizeExe(b, "size-one-icon", "examples/size_one_icon.zig", target, size_opt, size_mod);
    const all = sizeExe(b, "size-lookup", "examples/size_lookup.zig", target, size_opt, size_mod);
    const checker = b.addExecutable(.{
        .name = "size-check",
        .root_module = b.createModule(.{
            .root_source_file = b.path("tools/size_check.zig"),
            .target = b.graph.host,
            .optimize = .Debug,
        }),
    });
    const run_check = b.addRunArtifact(checker);
    run_check.addArtifactArg(one);
    run_check.addArtifactArg(all);
    run_check.has_side_effects = true;
    const size_step = b.step("size-check", "Prove that unreferenced icons are not embedded");
    size_step.dependOn(&run_check.step);
    size_step.dependOn(&b.addInstallArtifact(one, .{}).step);
    size_step.dependOn(&b.addInstallArtifact(all, .{}).step);
}

fn sizeExe(
    b: *std.Build,
    name: []const u8,
    path: []const u8,
    target: std.Build.ResolvedTarget,
    optimize: std.builtin.OptimizeMode,
    zlucide: *std.Build.Module,
) *std.Build.Step.Compile {
    return b.addExecutable(.{
        .name = name,
        .root_module = b.createModule(.{
            .root_source_file = b.path(path),
            .target = target,
            .optimize = optimize,
            .strip = true,
            .imports = &.{.{ .name = "zlucide", .module = zlucide }},
        }),
    });
}
