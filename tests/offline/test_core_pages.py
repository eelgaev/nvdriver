#!/usr/bin/env python3
"""The 4 KiB units of the Rust core against 4 KiB and 64 KiB kernel pages (kernel-open/nvidia/core_pages.c).

Compiles the production file against a model of rmapi_node.c's records whose kernel pages have unrelated DMA
addresses, so a wrong page or a wrong offset gives a wrong address."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
LINUX = r"""
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32; typedef int32_t s32; typedef uint64_t u64;
#define U64_MAX UINT64_MAX
#define PAGE_SIZE (1UL << PAGE_SHIFT)
#define PAGE_MASK (~(PAGE_SIZE - 1))
#define PAGE_ALIGN(x) (((x) + PAGE_SIZE - 1) & PAGE_MASK)
struct page;
"""
HARNESS = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "core_pages.c"
enum { RECORD = 5 };   /* kernel pages of the one record */
static u64 seen[4];
static u64 dma_of(u64 page) { return ((page * 7 + 3) % 11 + 1) << 20; }
static u64 phys_of(u64 page) { return ((page * 5 + 2) % 13 + 1) << 24; }
u32 nv_rs_rmapi_os_alloc_pages(u64 n, u64 page, bool c, u32 cache, u64 *t)
{ seen[0] = n; seen[1] = page; *t = 9; return 0; }
u32 nv_rs_rmapi_os_alloc_rusd(u32 g, u64 n, u64 *t, u64 *d) { seen[0] = n; return 0; }
u32 nv_rs_rmapi_os_lock_user_pages(u64 a, u64 n, bool w, u64 *t) { seen[0] = n; seen[1] = a; return 0; }
u32 nv_rs_rmapi_os_user_map(u64 t, u64 i, u32 off, u64 *a)
{ if (i >= RECORD || off >= PAGE_SIZE) return 0x1f; *a = phys_of(i) + off; return 0; }
u32 nv_rs_rmapi_os_match_offset(u64 t, u64 a, u64 *i)
{ for (u64 p = 0; p < RECORD; p++) if (phys_of(p) == a) { *i = p; return 0; } return 0x57; }
u32 nv_rs_rmapi_os_add_context(s32 d, u32 p, u64 t, u64 i, u32 c, u64 area) { seen[0] = i; seen[1] = area; return 0; }
u32 nv_rs_rmapi_os_page_structs(u64 t, struct page **o, u32 *n) { return 0; }
u32 nv_rs_rmapi_os_page_dma(u32 g, u64 t, u64 i, u64 *d) { if (i >= RECORD) return 0x1f; *d = dma_of(i); return 0; }
u32 nv_rs_rmapi_os_page_dma_batch(u32 g, u64 t, u64 s, u64 n, u64 *d)
{ if (!d || !n || s >= RECORD || n > RECORD - s) return 0x1f;
  for (u64 k = 0; k < n; k++) d[k] = dma_of(s + k);
  return 0; }
u32 nv_rs_rmapi_os_page_dma_peek_batch(u32 g, u64 t, u64 s, u64 n, u64 *d)
{ return nv_rs_rmapi_os_page_dma_batch(g, t, s, n, d); }
u32 nv_rs_rmapi_os_dma_single_seg(u32 g, u64 t, u64 s, u64 n, u64 *b)
{ if (!n || s >= RECORD || n > RECORD - s) return 0x1f; *b = (1ULL << 40) + s * PAGE_SIZE; return 0; }

int main(void)
{
    const u64 per = PAGE_SIZE / 4096, total = RECORD * per;
    u64 out[total + 2], t, a, back;
    u32 n = 0;
    for (u64 i = 0; i < total; i++) {
        u64 want = dma_of(i / per) + i % per * 4096;
        assert(!nv_rs_core_page_dma(0, 1, i, &a) && a == want);
        assert(!nv_rs_core_user_map(1, i, 0x123, &a) && a == phys_of(i / per) + i % per * 4096 + 0x123);
        assert(!nv_rs_core_match_offset(1, a & ~0xfffULL, &back) && back == i);
        for (u64 c = 1; i + c <= total; c++) {
            batch_fn *f[] = { nv_rs_core_page_dma_batch, nv_rs_core_page_dma_peek_batch };
            for (int k = 0; k < 2; k++) {
                memset(out, 0xee, sizeof(out));
                assert(!f[k](0, 1, i, c, out));
                for (u64 j = 0; j < c; j++)
                    assert(out[j] == dma_of((i + j) / per) + (i + j) % per * 4096);
                assert(out[c] == 0xeeeeeeeeeeeeeeeeULL);   /* never past the caller's buffer */
            }
            assert(!nv_rs_core_dma_single_seg(0, 1, i, c, &a) && a == (1ULL << 40) + i * 4096);
        }
        assert(nv_rs_core_page_dma_batch(0, 1, i, total, out) == (i ? 0x1f : 0));
    }
    assert(nv_rs_core_page_dma(0, 1, total, &a) && nv_rs_core_page_dma(0, 1, U64_MAX, &a));
    assert(nv_rs_core_page_dma_batch(0, 1, 0, 0, out) == 0x1f);
    assert(nv_rs_core_dma_single_seg(0, 1, U64_MAX, 2, &a) == 0x1f);
    assert(nv_rs_core_user_map(1, 0, 4096, &a) == 0x1f);
    assert(nv_rs_core_match_offset(1, 1ULL << 50, &back) == 0x57);
    for (u64 c = 1; c < 3 * per + 2; c++) {
        assert(!nv_rs_core_alloc_pages(c, 4096, false, 0, &t) && seen[0] == (c + per - 1) / per && seen[1] == PAGE_SIZE);
        assert(!nv_rs_core_alloc_rusd(0, c, &t, &a) && seen[0] == (c + per - 1) / per);
        assert(!nv_rs_core_lock_user_pages(PAGE_SIZE, c, true, &t) && seen[0] == (c + per - 1) / per);
    }
    assert(!nv_rs_core_alloc_pages(0, 4096, false, 0, &t) && seen[0] == 0);   /* refused by the callee */
    assert(nv_rs_core_alloc_pages(1, 65536, false, 0, &t) == 0x56);
    assert(!nv_rs_core_add_context(0, 3, 1, per + per - 1, 0, 4096) && seen[0] == (2 * per - 1) / per && seen[1] == PAGE_SIZE);
    if (per > 1) {
        assert(nv_rs_core_lock_user_pages(4096, 1, true, &t) == 0x56);
        assert(nv_rs_core_page_structs(1, 0, &n) == 0x56);
    } else {
        assert(!nv_rs_core_page_structs(1, 0, &n));
    }
    puts("ok");
}
"""


class CorePages(unittest.TestCase):
    def run_with(self, shift):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "linux").mkdir()
            (tmp / "linux/types.h").write_text("#pragma once\n" + LINUX)
            (tmp / "linux/mm.h").write_text('#include "types.h"\n')
            (tmp / "t.c").write_text(HARNESS)
            subprocess.run(
                ["cc", "-Wall", "-Werror", "-g", "-fsanitize=address,undefined", f"-DPAGE_SHIFT={shift}",
                 f"-I{tmp}", f"-I{ROOT}/kernel-open/nvidia", "-o", tmp / "t", tmp / "t.c"], check=True)
            self.assertEqual(subprocess.run([tmp / "t"], check=True, capture_output=True, text=True).stdout, "ok\n")

    def test_4k_kernel_pages(self):
        self.run_with(12)

    def test_64k_kernel_pages(self):
        self.run_with(16)


if __name__ == "__main__":
    unittest.main()
