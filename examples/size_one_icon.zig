//! Size probe: references exactly ONE icon.
const lucide = @import("zlucide");

var index: usize = 0;

pub fn main() u8 {
    const data = lucide.icons.search;
    // volatile read keeps the whole slice alive without any I/O
    const i = @as(*volatile usize, &index).*;
    return data[i % data.len];
}
