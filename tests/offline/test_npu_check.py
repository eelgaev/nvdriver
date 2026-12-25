#!/usr/bin/env python3
"""The PCI probe's look at a POWER9's NVLink devices (kernel-open/nvidia/npu_adapter.c).

Compiles the production file against simulated link devices, whose capability is laid out as in skiboot's
doc/nvlink.rst, and fails on any read of the procedure status and on any write."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
typedef uint8_t u8; typedef uint32_t u32;
struct device { int unused; };
struct pci_dev { struct device dev; int cap; u32 header, link; };
#define PCI_CAP_ID_VNDR 9
#define IS_ENABLED(x) x
#define pci_name(p) "link"
#define dev_info(d, ...) printf(__VA_ARGS__)
#define dev_warn dev_info
#define dev_err dev_info
static struct pci_dev links[3]; static int present;
static struct pci_dev *pnv_pci_get_npu_dev(struct pci_dev *g, int i) { (void)g; return i < present ? &links[i] : 0; }
static int pci_find_capability(struct pci_dev *p, int id) { return id == PCI_CAP_ID_VNDR ? p->cap : 0; }
static int pci_read_config_dword(struct pci_dev *p, int at, u32 *v)
{
    assert(at == p->cap || at == p->cap + 12); /* + 4 would run a step of a procedure */
    *v = at == p->cap ? p->header : p->link;
    return 0;
}
/* the rule itself is tested in src/nvidia/src/gpu/npu2_tests.rs */
bool nv_rs_npu_link_parse(u32 header, u32 word, u8 *link, bool *gpu, bool *out)
{ *link = word; *gpu = word >> 8 & 1; *out = word >> 9 & 1; return header == 0x02100009; }
"""
MAIN = r"""
static int check(int n, u32 last_link, u32 last_header, int cap)
{
    struct pci_dev gpu = {{0}};
    present = n;
    for (int i = 0; i < 3; i++) links[i] = (struct pci_dev){{0}, 0x80, 0x02100009, 0x100 | i};
    if (n) links[n - 1] = (struct pci_dev){{0}, cap, last_header, last_link};
    return nv_rs_npu_check(&gpu);
}
int main(void)
{
#ifdef NV_RS_HAVE_PNV_NPU
    assert(check(0, 0, 0, 0) == 0);
    assert(check(3, 0x102, 0x02100009, 0x80) == 0);
    assert(check(3, 0x302, 0x02100009, 0x80) == -EBUSY); /* one link was used */
    assert(check(3, 0x102, 0x01100009, 0x80) == -EBUSY); /* unknown version */
    assert(check(3, 0x102, 0x02100009, 0) == -EBUSY);    /* no capability */
#else
    assert(check(0, 0, 0, 0) == (CONFIG_PPC_POWERNV ? -EOPNOTSUPP : 0));
#endif
    return 0;
}
"""


class NpuCheck(unittest.TestCase):
    def run_with(self, *defines):
        source = (ROOT / "kernel-open/nvidia/npu_adapter.c").read_text()
        for include in ('#include "npu_adapter.h"', "#include <asm/pci.h>"):
            self.assertIn(include, source)
            source = source.replace(include, "")
        with tempfile.TemporaryDirectory() as directory:
            c = pathlib.Path(directory, "t.c")
            c.write_text(HARNESS + source + MAIN)
            program = pathlib.Path(directory, "t")
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wno-unused-function", "-Wno-unused-variable", *defines,
                            "-o", program, c], check=True)
            return subprocess.run([program], check=True, capture_output=True, text=True).stdout

    def test_links_are_reported_and_a_used_one_refuses_the_gpu(self):
        out = self.run_with("-DNV_RS_HAVE_PNV_NPU", "-DCONFIG_PPC_POWERNV=1")
        self.assertIn("3 NVLinks to the CPU are not used", out)
        self.assertIn("there is no ATS", out)
        self.assertEqual(out.count("refusing this GPU, untouched"), 3)

    def test_kernels_without_the_lookup(self):
        self.assertEqual(self.run_with("-DCONFIG_PPC_POWERNV=0"), "")
        self.assertIn("refusing this GPU", self.run_with("-DCONFIG_PPC_POWERNV=1"))


if __name__ == "__main__":
    unittest.main()
