//! Size probe: uses the opt-in dynamic lookup (embeds every icon).
const lucide = @import("zlucide");

var index: usize = 0;

pub fn main() u8 {
    const i = @as(*volatile usize, &index).*;
    const name = lucide.lookup.entries[i % lucide.lookup.entries.len].name;
    const data = lucide.lookup.byName(name) orelse return 1;
    return data[i % data.len];
}
