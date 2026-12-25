#!/usr/bin/env python3
"""tools/ppc64_codegen.py against words produced by GNU as 2.42, and the module checker on a PowerPC object."""
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import ppc64_codegen as ppc  # noqa: E402

# instruction=word, assembled with powerpc64-linux-as -mlittle -mpower10 -many.
BAD = """
lvsl_1,2,3=7c22180c lvsr_1,2,3=7c22184c lvebx_1,2,3=7c22180e lvehx_1,2,3=7c22184e lvewx_1,2,3=7c22188e
lvx_1,2,3=7c2218ce lvxl_1,2,3=7c221ace stvebx_1,2,3=7c22190e stvehx_1,2,3=7c22194e stvewx_1,2,3=7c22198e
stvx_1,2,3=7c2219ce stvxl_1,2,3=7c221bce lfsx_1,2,3=7c221c2e lfsux_1,2,3=7c221c6e lfdx_1,2,3=7c221cae
lfdux_1,2,3=7c221cee stfsx_1,2,3=7c221d2e stfsux_1,2,3=7c221d6e stfdx_1,2,3=7c221dae stfdux_1,2,3=7c221dee
lfiwax_1,2,3=7c221eae lfiwzx_1,2,3=7c221eee stfiwx_1,2,3=7c221fae lfdpx_2,2,3=7c421e2e stfdpx_2,2,3=7c421f2e
lxsiwzx_1,2,3=7c221818 lxsiwax_1,2,3=7c221898 stxsiwx_1,2,3=7c221918 lxvx_1,2,3=7c221a18 lxvl_1,2,3=7c221a1a
lxvll_1,2,3=7c221a5a lxvdsx_1,2,3=7c221a98 lxvwsx_1,2,3=7c221ad8 stxvx_1,2,3=7c221b18 stxvl_1,2,3=7c221b1a
stxvll_1,2,3=7c221b5a lxsspx_1,2,3=7c221c18 lxsdx_1,2,3=7c221c98 stxsspx_1,2,3=7c221d18 stxsdx_1,2,3=7c221d98
lxvw4x_1,2,3=7c221e18 lxvh8x_1,2,3=7c221e58 lxvd2x_1,2,3=7c221e98 lxvb16x_1,2,3=7c221ed8
stxvw4x_1,2,3=7c221f18 stxvh8x_1,2,3=7c221f58 stxvd2x_1,2,3=7c221f98 stxvb16x_1,2,3=7c221fd8
lxsibzx_1,2,3=7c221e1a lxsihzx_1,2,3=7c221e5a stxsibx_1,2,3=7c221f1a stxsihx_1,2,3=7c221f5a
lxvrbx_1,2,3=7c22181a lxvrhx_1,2,3=7c22185a lxvrwx_1,2,3=7c22189a lxvrdx_1,2,3=7c2218da
stxvrbx_1,2,3=7c22191a stxvrhx_1,2,3=7c22195a stxvrwx_1,2,3=7c22199a stxvrdx_1,2,3=7c2219da
lxvpx_2,2,3=7c421a9a stxvpx_2,2,3=7c421b9a mfvsrd_1,2=7c410066 mfvsrwz_1,2=7c4100e6 mtvsrd_1,2=7c220166
mtvsrwa_1,2=7c2201a6 mtvsrwz_1,2=7c2201e6 mfvsrld_1,2=7c410266 mtvsrws_1,2=7c220326 mtvsrdd_1,2,3=7c221b66
tbegin._0=7c00051d tend._0=7c00055d tcheck_0=7c00059c tsr._0=7c0005dd tabort._1=7c01071d
tabortwc._0,1,2=7c01161d tabortdc._0,1,2=7c01165d tabortwci._0,1,2=7c01169d tabortdci._0,1,2=7c0116dd
treclaim._1=7c01075d trechkpt.=7c0007dd lfs_1,0(3)=c0230000 lfd_1,0(3)=c8230000 stfd_1,0(3)=d8230000
stfdu_1,8(3)=dc230008 lxsd_1,0(3)=e4230002 lxv_1,0(3)=f4230001 stxv_1,0(3)=f4230005 fadd_1,2,3=fc22182a
fadds_1,2,3=ec22182a fmr_1,2=fc201090 xxlor_1,2,3=f0221c90 vaddubm_1,2,3=10221800 vxor_1,2,3=10221cc4
mffs_1=fc20048e
"""
GOOD = """
maddhd_3,4,5,6=106429b0 maddhdu_3,4,5,6=106429b1 maddld_3,4,5,6=106429b3 isel_3,4,5,0=7c64281e
isel_3,4,5,31=7c642fde isel_3,4,5,12=7c642b1e addo_3,4,5=7c642e14 subfo_3,4,5=7c642c50 mulldo_3,4,5=7c642dd2
divdo_3,4,5=7c642fd2 nego_3,4=7c6404d0 addeo_3,4,5=7c642d14 mullwo_3,4,5=7c642dd6 divwo_3,4,5=7c642fd6
addco_3,4,5=7c642c14 subfco_3,4,5=7c642c10 addzeo_3,4=7c640594 divwuo_3,4,5=7c642f96 divduo_3,4,5=7c642f92
subfeo_3,4,5=7c642d10 subfzeo_3,4=7c640590 addmeo_3,4=7c6405d4 subfmeo_3,4=7c6405d0 divdeo_3,4,5=7c642f52
divdeuo_3,4,5=7c642f12 divweo_3,4,5=7c642f56 divweuo_3,4,5=7c642f16 mulhd_3,4,5=7c642892
mulhdu_3,4,5=7c642812 mulhw_3,4,5=7c642896 mulhwu_3,4,5=7c642816 modsd_3,4,5=7c642e12 modud_3,4,5=7c642a12
modsw_3,4,5=7c642e16 moduw_3,4,5=7c642a16 sradi_3,4,63=7c83fe76 sradi_3,4,1=7c830e74 extswsli_3,4,33=7c830ef6
srad_3,4,5=7c832e34 sraw_3,4,5=7c832e30 srawi_3,4,5=7c832e70 srd_3,4,5=7c832c36 srw_3,4,5=7c832c30
sld_3,4,5=7c832836 slw_3,4,5=7c832830 cntlzd_3,4=7c830074 cnttzd_3,4=7c830474 cnttzw_3,4=7c830434
popcntd_3,4=7c8303f4 popcntw_3,4=7c8302f4 popcntb_3,4=7c8300f4 bpermd_3,4,5=7c8329f8 cmpb_3,4,5=7c832bf8
setb_3,0=7c600100 cmprb_0,0,3,4=7c032180 cmpeqb_0,3,4=7c0321c0 cmpd_3,4=7c232000 cmpld_3,4=7c232040
cmpw_3,4=7c032000 ldarx_3,4,5=7c6428a8 lwarx_3,4,5=7c642828 lbarx_3,4,5=7c642868 lharx_3,4,5=7c6428e8
lqarx_6,4,5=7cc42a28 stdcx._3,4,5=7c6429ad stwcx._3,4,5=7c64292d stbcx._3,4,5=7c642d6d sthcx._3,4,5=7c642dad
stqcx._6,4,5=7cc4296d ldx_3,4,5=7c64282a ldux_3,4,5=7c64286a lwzx_3,4,5=7c64282e lwzux_3,4,5=7c64286e
lwax_3,4,5=7c642aaa lbzx_3,4,5=7c6428ae lbzux_3,4,5=7c6428ee lhzx_3,4,5=7c642a2e lhax_3,4,5=7c642aae
stdx_3,4,5=7c64292a stwx_3,4,5=7c64292e stwux_3,4,5=7c64296e stbx_3,4,5=7c6429ae sthx_3,4,5=7c642b2e
sthux_3,4,5=7c642b6e ldbrx_3,4,5=7c642c28 lwbrx_3,4,5=7c642c2c lhbrx_3,4,5=7c642e2c stdbrx_3,4,5=7c642d28
stwbrx_3,4,5=7c642d2c sthbrx_3,4,5=7c642f2c lbzcix_3,4,5=7c642eaa lwzcix_3,4,5=7c642e2a ldcix_3,4,5=7c642eea
stwcix_3,4,5=7c642f2a stdcix_3,4,5=7c642fea extsb_3,4=7c830774 extsh_3,4=7c830734 extsw_3,4=7c8307b4
and_3,4,5=7c832838 or_3,4,5=7c832b78 xor_3,4,5=7c832a78 nand_3,4,5=7c832bb8 nor_3,4,5=7c8328f8
eqv_3,4,5=7c832a38 andc_3,4,5=7c832878 orc_3,4,5=7c832b38 mfcr_3=7c600026 mtcrf_255,3=7c6ff120
mtocrf_1,3=7c701120 mfocrf_3,1=7c701026 mflr_3=7c6802a6 mtlr_3=7c6803a6 mtctr_3=7c6903a6 mfctr_3=7c6902a6
mftb_3=7c6c42a6 mfxer_3=7c6102a6 mfmsr_3=7c6000a6 mtmsrd_3=7c600164 sync=7c0004ac lwsync=7c2004ac
ptesync=7c4004ac eieio=7c0006ac dcbt_3,4=7c03222c dcbst_3,4=7c03206c dcbf_3,4=7c0320ac dcbz_3,4=7c0327ec
icbi_3,4=7c0327ac tlbie_3,4,0,0,1=7c811a64 slbie_3=7c001b64 copy_3,4=7c23260c paste._3,4=7c23270d
cpabort=7c00068c wait=7c00003c darn_3,1=7c6105e6 tw_31,0,0=7fe00008 td_1,3,4=7c232088 tdi_1,3,4=08230004
mulli_3,4,5=1c640005 rldicl_3,4,5,6=78832980 rlwinm_3,4,5,6,7=5483298e lq_6,0(4)=e0c40000 stq_6,0(4)=f8c40002
std_3,-8(1)=f861fff8 addi_1,1,64=38210040 ld_1,0(1)=e8210000 mcrxrx_0=7c000480 addex_3,4,5,0=7c642954
lwat_3,4,5=7c642c8c ldat_3,4,5=7c642ccc stdat_3,4,5=7c642dcc bctrl=4e800421
"""
STDU_1024, STDU_1040 = 0xf821fc01, 0xf821fbf1
BLR, NOP, ADDI_RESTORE = 0x4e800020, 0x60000000, 0x38210400


def table(text):
    return [(name, int(word, 16)) for name, word in (entry.rsplit("=", 1) for entry in text.split())]


def elf(words):
    """A little-endian ELFv2 relocatable with one function in .text."""
    text = b"".join(struct.pack("<I", word) for word in words)
    names = b"\0.text\0.symtab\0.strtab\0.shstrtab\0"
    strings = b"\0probe\0"
    symbols = bytes(24) + struct.pack("<IBBHQQ", 1, 0x12, 0, 1, 0, len(text))
    blobs = [(b"", 0, 0, 0, 0, 0), (text, 1, 6, 0, 0, 0), (symbols, 2, 0, 3, 1, 24),
             (strings, 3, 0, 0, 0, 0), (names, 3, 0, 0, 0, 0)]
    labels = [0, 1, 7, 15, 23]
    body, headers = b"", b""
    for (blob, kind, flags, link, info, entry), label in zip(blobs, labels):
        headers += struct.pack("<IIQQQQIIQQ", label, kind, flags, 0, 64 + len(body) if kind else 0,
                               len(blob), link, info, 8, entry)
        body += blob + bytes(-len(blob) % 8)
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    return struct.pack("<16sHHIQQQIHHHHHH", ident, 1, 21, 1, 0, 0, 64 + len(body), 2, 64, 0, 0, 64,
                       len(blobs), 4) + body + headers


class Decoder(unittest.TestCase):
    def test_every_fp_vector_and_tm_instruction_is_refused(self):
        self.assertEqual([n for n, w in table(BAD) if not ppc.forbidden(w)], [])

    def test_integer_and_system_instructions_pass(self):
        self.assertEqual([n for n, w in table(GOOD) if ppc.forbidden(w)], [])

    def test_no_x_form_overlaps_isel(self):
        # isel is identified by the low five bits of the extended opcode alone.
        self.assertEqual([xo for xo in ppc._X_FORM_KIND if xo & 31 == 15], [])

    def test_stack(self):
        self.assertEqual(ppc.stack_change(STDU_1024), 1024)
        self.assertEqual(ppc.stack_change(0xf821ffe1), 32)      # stdu r1,-32(r1)
        self.assertEqual(ppc.stack_change(ADDI_RESTORE), 0)
        self.assertEqual(ppc.stack_change(0xf9430009), 0)       # stdu r10,8(r3)
        for word in (0x7c21616a, 0x3821ff00, 0x3c21ffff):       # stdux r1,r1,r12; addi/addis r1,r1,<0
            self.assertIsNone(ppc.stack_change(word), hex(word))

    def test_scan_skips_data_words_and_names_functions(self):
        lfd = dict(table(BAD))["lfd_1,0(3)"]
        code = struct.pack("<6I", lfd, lfd, STDU_1024, NOP, lfd, BLR)
        bad, unbounded, frames = ppc.scan(code, {0}, {8: "first", 16: "second"})
        self.assertEqual([(n, o) for n, o, _, _ in bad], [("second", 16)])
        self.assertEqual((unbounded, frames), (set(), {"first": 1024}))

    def test_loader_relocations(self):
        self.assertIn("R_PPC64_TOC16_LO_DS", ppc.LOADER_RELOCATIONS)
        for missing in ("R_PPC64_REL14", "R_PPC64_GOT16_HA", "R_PPC64_PLT16_HA"):
            self.assertNotIn(missing, ppc.LOADER_RELOCATIONS)


class Checker(unittest.TestCase):
    def check(self, words):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "probe.o"
            path.write_bytes(elf(words))
            result = subprocess.run([sys.executable, str(ROOT / "tools/check_kernel_module.py"), str(path),
                                     "--object-only"], text=True, capture_output=True)
        self.assertTrue(result.stdout, result.stderr)
        return json.loads(result.stdout), result.stderr

    def test_clean_object(self):
        report, _ = self.check([STDU_1024, ADDI_RESTORE, BLR])
        failed = [name for name, passed in report["checks"].items() if not passed]
        self.assertEqual(failed, ["protocol_exports_present"])    # the probe exports nothing
        self.assertEqual(report["largest_stack"], 1024)

    def test_large_frame(self):
        report, _ = self.check([STDU_1040, BLR])
        self.assertFalse(report["checks"]["bounded_fixed_function_stack"])

    def test_fp_and_variable_stack(self):
        report, stderr = self.check([dict(table(BAD))["fmr_1,2"], 0x7c21616a, BLR])
        self.assertFalse(report["checks"]["no_PPC64_FP_or_vector"])
        self.assertFalse(report["checks"]["no_PPC64_variable_stack"])
        self.assertIn("FP/VSX instruction fc201090 in probe", stderr)


if __name__ == "__main__":
    unittest.main()
