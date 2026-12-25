"""Decode the PowerPC instructions the kernel-object gate cares about.

A host objdump often cannot disassemble powerpc64le, so this reads the 32-bit
instruction words itself. Encodings: Power ISA 3.0B/3.1, appendix "Opcode Maps".
Kernel code may use neither the FPU nor AltiVec/VSX: the interrupted task's
registers are live. rustc cannot disable the scalar FPU on this target, so the
object has to be checked.
"""
import struct

# Relocation types arch/powerpc/kernel/module_64.c applies to a module (Linux 6.12).
# REL14 is absent: a conditional branch to another section cannot be loaded.
LOADER_RELOCATIONS = {'R_PPC64_' + name for name in (
    'NONE ADDR32 ADDR64 TOC TOC16 TOC16_LO TOC16_DS TOC16_LO_DS TOC16_HA REL24 REL24_NOTOC REL64 '
    'REL32 TOCSAVE ENTRY REL16_HA REL16_LO').split()}
R_PPC64_ADDR64, R_PPC64_REL64 = 38, 44

# Primary opcodes that always name an FP, vector or VSX register.
_FP_VECTOR = {*range(48, 56), 57, 59, 60, 61, 63}
# Primary opcode 4 is AltiVec except the integer maddhd, maddhdu and maddld.
_INTEGER_MADD = {48, 49, 51}
# Primary opcode 31, 10-bit extended opcode.
_X_FORM = {
    'AltiVec load/store': {6, 7, 38, 39, 71, 103, 135, 167, 199, 231, 359, 487},
    'FP load/store': {535, 567, 599, 631, 663, 695, 727, 759, 791, 855, 887, 919, 983},
    'VSX load/store': {12, 13, 45, 76, 77, 109, 140, 141, 173, 205, 237, 268, 269, 300, 301, 332, 333,
                       364, 396, 397, 428, 429, 461, 524, 588, 652, 716, 780, 781, 812, 813, 844, 876,
                       908, 909, 940, 941, 972, 1004},
    'VSX move': {51, 115, 179, 211, 243, 307, 403, 435},
    'transactional memory': {654, 686, 718, 750, 782, 814, 846, 878, 910, 942, 1006},
}
_X_FORM_KIND = {xo: kind for kind, xos in _X_FORM.items() for xo in xos}


def forbidden(word):
    """Why kernel code may not contain this instruction, or None."""
    op = word >> 26
    if op in _FP_VECTOR:
        return 'FP/VSX'
    if op == 4:
        return None if word & 0x3f in _INTEGER_MADD else 'AltiVec'
    if op == 1:
        return 'prefixed (POWER10)'
    if op == 31:
        return _X_FORM_KIND.get(word >> 1 & 0x3ff)
    return None


def stack_change(word):
    """Bytes a fixed stack push allocates, None for any other growth of r1, 0 for the rest."""
    op, target, base = word >> 26, word >> 21 & 31, word >> 16 & 31
    if op == 62 and word & 3 == 1 and base == 1:             # stdu rS,DS(r1)
        offset = (word & 0xfffc) - ((word & 0x8000) << 1)
        return -offset if offset < 0 else 0
    if op == 37 and base == 1:                               # stwu
        return None
    if op == 31 and base == 1 and word >> 1 & 0x3ff in (181, 183):  # stdux, stwux
        return None
    if op in (14, 15) and target == 1 and word & 0x8000:     # addi/addis r1,rA,negative
        return None
    return 0


def scan(code, data_offsets, functions):
    """Check one code section.

    data_offsets: 8-byte words inside the section that are data (the ELFv2 large
    model stores the TOC distance in front of a function). functions: {offset: name}.
    Returns (forbidden instructions, functions with unbounded frames, {function: frame bytes}).
    """
    data = {o for start in data_offsets for o in (start, start + 4)}
    bad, unbounded, frames, name = [], set(), {}, '?'
    for offset, (word,) in zip(range(0, len(code), 4), struct.iter_unpack('<I', code[:len(code) & ~3])):
        name = functions.get(offset, name)
        if offset in data:
            continue
        kind = forbidden(word)
        if kind:
            bad.append((name, offset, f'{word:08x}', kind))
        size = stack_change(word)
        if size is None:
            unbounded.add(name)
        elif size:
            frames[name] = frames.get(name, 0) + size
    return bad, unbounded, frames
