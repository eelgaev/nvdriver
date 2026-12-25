#!/usr/bin/env python3
"""Generate src/nvidia/src/rmapi/r550_tables.rs from NVIDIA's MIT-licensed SDK headers.

Compiles every ctrl/class/alloc header of two open-gpu-kernel-modules checkouts (550.54.15
and 580.178.04), reads the member offsets back from the debug information with gdb, and
writes the byte runs that move each member of a changed structure from one layout to the
other. A member that exists in 550 only, or whose width changed, stops the generator until
its control is listed in `translated` as refused.

    python3 tools/generate_r550_tables.py --old ogkm-550.54.15 --new ogkm-580.178.04
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUTPUT = REPO / "src/nvidia/src/rmapi/r550_tables.rs"
CONTROL_TABLE = REPO / "src/nvidia/src/rmapi/control_table.rs"
GDB_SCRIPT = r'''
import gdb, json, os, re
ELEMENTS = (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION, gdb.TYPE_CODE_ARRAY)
def flat(kind, offset, path, out):
    kind = kind.strip_typedefs()
    if kind.code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
        for field in kind.fields():
            if field.bitsize:
                raise SystemExit("bit-field in " + path)
            flat(field.type, offset + field.bitpos // 8, path + "." + (field.name or ""), out)
    elif kind.code == gdb.TYPE_CODE_ARRAY:
        target = kind.target()
        low, high = kind.range()
        for index in range(high - low + 1):
            flat(target, offset + index * target.sizeof, "%s[%d]" % (path, index), out)
    else:
        out.append((path, offset, kind.sizeof))
wanted = json.load(open(os.environ["R550_WANTED"]))
result = {}
for name in wanted:
    try:
        kind = gdb.lookup_type(name).strip_typedefs()
    except gdb.error:
        continue
    leaves = []
    flat(kind, 0, "", leaves)
    result[name] = [kind.sizeof, leaves]
json.dump(result, open(os.environ["R550_RESULT"], "w"))
'''
# NV_ESC_RM_ALLOC parameter blocks, by a class that takes them.
ALLOCATIONS = {
    0xC36F: "NV_CHANNEL_ALLOC_PARAMS",
    0x90F1: "NV_VASPACE_ALLOCATION_PARAMETERS",
    0x00FE: "NV_MEMORY_MAPPER_ALLOCATION_PARAMS",
}
# Whole ioctl blocks, by escape number.
ESCAPES = {
    0x57: "NVOS46_PARAMETERS",
    0xD9: "nv_ioctl_export_to_dma_buf_fd_t",
}
# Interfaces whose 550 form is refused rather than translated: display, vGPU, GSP-internal,
# fabric and confidential computing, and the few with members that have no 580 counterpart.
def translated(command):
    return not (
        command >> 16 in (0x0073, 0x00F1, 0x00F8, 0x00FB, 0x00FD, 0x00FE, 0x30F1, 0x5070, 0x5080,
                          0xA081, 0xA084, 0xC372, 0xC56F, 0x208F)
        or command >> 8 in (0x20800A, 0x208040, 0x208027, 0x208036, 0x208038, 0xA06C02)
        or command in (0xA06F0303, 0x00000282, 0x00000287, 0x00000604, 0x0000013B, 0x00801E02,
                       0x00800297, 0x00800298, 0x208001E3, 0x208001F5, 0x20803401, 0x20803402, 0x00000502,
                       0x00801802, 0x00DA0002, 0x20801342, 0x20803039, 0x20803400)
    )


def compile_headers(root, work):
    sdk = root / "src/common/sdk/nvidia/inc"
    dirs = [sdk, root / "kernel-open/common/inc",
            root / "src/nvidia/arch/nvalloc/unix/include", root / "src/common/inc"]
    headers = ["nvtypes.h", "nvos.h", "nvlimits.h"]
    headers.append("nv-ioctl.h")
    for sub in ("ctrl", "class", "alloc"):
        headers += sorted(str(p.relative_to(sdk)) for p in (sdk / sub).rglob("*.h"))
    source = work / "all.c"
    source.write_text("#include <stddef.h>\n#include <stdint.h>\n"
                      + "".join(f'#include "{h}"\n' for h in headers))
    include = [arg for d in dirs for arg in ("-I", str(d))]
    subprocess.run(["gcc", "-g", "-w", "-fno-eliminate-unused-debug-types", *include,
                    "-c", str(source), "-o", str(work / "all.o")], check=True)
    commands = {}
    for header in headers:
        path = next((d / header for d in dirs if (d / header).exists()), None)
        text = path.read_text(errors="replace") if path else ""
        for name, value, params in re.findall(
                r"#define\s+NV\w+_CTRL_CMD_(\w+)\s+\((0x[0-9a-fA-F]+)U?\)\s*/\*[^*]*\|\s*(\w+)_MESSAGE_ID",
                text):
            commands[int(value, 16)] = params
    return commands


def layouts(work, names):
    (work / "wanted").write_text(json.dumps(names))
    (work / "dump.py").write_text(GDB_SCRIPT)
    env = dict(os.environ, R550_WANTED=str(work / "wanted"), R550_RESULT=str(work / "result"))
    subprocess.run(["gdb", "-nx", "-batch", "-ex", f"source {work}/dump.py", str(work / "all.o")],
                   check=True, env=env, stdout=subprocess.DEVNULL)
    return json.loads((work / "result").read_text())


def byte_runs(name, old, new):
    """[old offset, new offset, length, count, old stride, new stride] runs, or raise."""
    target = {path: (offset, size) for path, offset, size in new[1]}
    shape = {}
    for path, _, _ in new[1]:
        shape.setdefault(re.sub(r"\[\d+\]", "[]", path), True)
    moves = {}
    for path, offset, size in old[1]:
        if path not in target:
            if re.sub(r"\[\d+\]", "[]", path) in shape:
                continue  # beyond the end of a shorter 580 array
            raise ValueError(f"{name}{path}: not in the new layout")
        place, width = target[path]
        if width != size:
            raise ValueError(f"{name}{path}: {size} bytes became {width}")
        for i in range(size):
            if moves.setdefault(offset + i, place + i) != place + i:
                raise ValueError(f"{name}{path}: union members move differently")
    flat = []
    for offset in sorted(moves):
        place = moves[offset]
        if flat and flat[-1][0] + flat[-1][2] == offset and flat[-1][1] + flat[-1][2] == place:
            flat[-1][2] += 1
        # padding between two members that move together
        elif flat and offset - place == flat[-1][0] - flat[-1][1] and place > flat[-1][1] \
                and offset - (flat[-1][0] + flat[-1][2]) < 8:
            flat[-1][2] = offset + 1 - flat[-1][0]
        else:
            flat.append([offset, place, 1])
    runs = []
    index = 0
    while index < len(flat):
        best = (1, 1, 0, 0)
        for period in range(1, 9):
            if index + period >= len(flat):
                break
            steps = [flat[index + period][k] - flat[index][k] for k in (0, 1)]
            count = 1
            while index + (count + 1) * period <= len(flat) and all(
                    flat[index + count * period + j] == [flat[index + j][0] + count * steps[0],
                                                         flat[index + j][1] + count * steps[1],
                                                         flat[index + j][2]]
                    for j in range(period)):
                count += 1
            if count > 1 and count * period > best[0] * best[1]:
                best = (period, count, *steps)
        period, count, old_step, new_step = best
        for j in range(period):
            runs.append([*flat[index + j], count, old_step, new_step])
        index += period * count
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--new", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    exported = {int(i.replace("_", ""), 0): int(s.replace("_", ""), 0) for i, s in re.findall(
        r"\bm\(\s*[\w]+,\s*(\w+),\s*\w+,\s*\w+,\s*(\w+)", CONTROL_TABLE.read_text())}
    found = []
    with tempfile.TemporaryDirectory() as scratch:
        for label, root in (("old", args.old), ("new", args.new)):
            work = Path(scratch) / label
            work.mkdir()
            commands = compile_headers(root.resolve(), work)
            found.append((commands, layouts(work, sorted(set(commands.values())) + [*ALLOCATIONS.values(), *ESCAPES.values()])))
    (old_commands, old), (new_commands, new) = found
    entries, refused, runs, problems = [], [], [], []

    def add(rows, key, name, new_name):
        try:
            moved = byte_runs(name, old[name], new[new_name])
        except ValueError as error:
            problems.append(f"{key:#010x} {error}")
            return
        rows.append((key, old[name][0], new[new_name][0], len(runs), len(moved), name))
        runs.extend(moved)

    for command, name in sorted(old_commands.items()):
        if command not in exported or name not in old:
            continue
        new_name = new_commands.get(command)
        if new_name in new and old[name][0] == exported[command] \
                and {tuple(x) for x in old[name][1]} <= {tuple(x) for x in new[new_name][1]}:
            continue
        if not translated(command) or new_name not in new or new[new_name][0] != exported[command]:
            refused.append((command, name))
        else:
            add(entries, command, name, new_name)
    allocations, escapes = [], []
    for rows, wanted in ((allocations, ALLOCATIONS), (escapes, ESCAPES)):
        for key, name in wanted.items():
            add(rows, key, name, name)
    if problems:
        sys.exit("\n".join(problems))
    lines = ["//! Structures that differ between the 550.54.15 and 580.178.04 RM interfaces.",
             "//! Generated by tools/generate_r550_tables.py from the MIT-licensed",
             "//! open-gpu-kernel-modules headers; do not edit.", "",
             "use crate::rmapi::r550_translate::{Layout, Run};", "",
             "const fn r(old: u16, new: u16, len: u16, count: u16, old_step: u16, new_step: u16) -> Run {",
             "    Run {", "        old,", "        new,", "        len,", "        count,",
             "        old_step,", "        new_step,", "    }", "}",
             "const fn l(id: u32, old_size: u32, new_size: u32, first: u16, runs: u16) -> Layout {",
             "    Layout {", "        id,", "        old_size,", "        new_size,",
             "        first,", "        runs,", "    }", "}", ""]
    for title, rows, doc in (("CONTROLS", entries, "Controls whose parameters are translated, by command."),
                             ("ALLOCATIONS", allocations, "Allocation parameters, by a class that takes them."),
                             ("ESCAPES", escapes, "Whole ioctl blocks, by escape number.")):
        lines += [f"/// {doc}", f"pub static {title}: [Layout; {len(rows)}] = ["]
        for key, a, b, first, count, name in rows:
            lines += [f"    // {name}", f"    l(0x{key:x}, {a}, {b}, {first}, {count}),"]
        lines += ["];", ""]
    lines += ["/// Controls whose 550 parameters differ and are not translated.",
              f"pub static REFUSED: [u32; {len(refused)}] = ["]
    lines += [f"    0x{command:x}, // {name}" for command, name in refused] + ["];", ""]
    lines += [f"pub static RUNS: [Run; {len(runs)}] = ["]
    lines += ["    r({}, {}, {}, {}, {}, {}),".format(*run) for run in runs] + ["];", ""]
    args.output.write_text("\n".join(lines))
    subprocess.run(["rustfmt", "--edition", "2024", str(args.output)], check=True)
    print(f"{len(entries)} controls, {len(allocations)} allocations, {len(refused)} refused, {len(runs)} runs")


if __name__ == "__main__":
    main()
