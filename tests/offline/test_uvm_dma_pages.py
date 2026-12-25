#!/usr/bin/env python3
"""The addresses the UVM bridge gives the GPU come from the DMA API (kernel-open/nvidia/uvm_dma_pages.c).

Compiles the production file for 4 KiB and 64 KiB kernel pages against a DMA API whose addresses have nothing to do
with the physical ones, and counts what stays mapped."""
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = ROOT / "kernel-open/nvidia/uvm_dma_pages.c"
HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8; typedef uint64_t u64, dma_addr_t;
#define PAGE_SIZE (1UL << PAGE_SHIFT)
#define PAGE_MASK (~(PAGE_SIZE - 1))
#define PFN_PHYS(n) ((u64)(n) << PAGE_SHIFT)
#define GFP_KERNEL 0
#define EXPORT_SYMBOL(x)
#define struct_size(p, m, n) (sizeof(*(p)) + (n) * sizeof((p)->m[0]))
#define kvzalloc(n, f) calloc(1, n)
#define DMA_BIDIRECTIONAL 0
#define dev_err_ratelimited(...) ((void)0)
#define DEFINE_MUTEX(x) int x
#define mutex_lock(x) assert(!(*(x))++)
#define mutex_unlock(x) assert(!--(*(x)))
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(x) struct list_head x = { &x, &x }
static void list_add(struct list_head *n, struct list_head *h)
{ n->next = h->next; n->prev = h; h->next->prev = n; h->next = n; }
static void list_del(struct list_head *n) { n->prev->next = n->next; n->next->prev = n->prev; }
#define list_for_each_entry(p, h, m) \
    for (p = (void *)((char *)(h)->next - offsetof(typeof(*p), m)); &p->m != (h); \
         p = (void *)((char *)p->m.next - offsetof(typeof(*p), m)))
struct device { int references; };
struct pci_dev { struct device dev; };
struct page { int unused; };
static struct device *get_device(struct device *d) { d->references++; return d; }
static void put_device(struct device *d) { assert(d->references-- > 0); }
static int frees;
static void kvfree(void *p) { free(p); }
static void free_pages_exact(void *p, size_t n) { assert(n); frees++; free(p); }
/* a page is known by its CPU address; its frame number is another number, its DMA address a third */
static struct page *virt_to_page(const void *p) { return (struct page *)p; }
static struct page *vmalloc_to_page(const void *p) { return (struct page *)p; }
static u64 page_to_pfn(struct page *p) { return ((uintptr_t)p >> PAGE_SHIFT) ^ 0x55; }
static int live, made, fail_at = -1; static bool bounced;
bool nv_rs_uvm_dma_maps_directly(struct device *d, u64 phys) { (void)d; (void)phys; return !bounced; }
static dma_addr_t dma_of(const void *p) { return ((uintptr_t)p & 0xffffffffULL) | 1ULL << 42; }
static dma_addr_t dma_map_page(struct device *d, struct page *p, size_t off, size_t n, int dir)
{ (void)d; (void)dir; assert(!off && n); if (made++ == fail_at) return ~0ULL; live++; return dma_of(p); }
static int dma_mapping_error(struct device *d, dma_addr_t a) { (void)d; return a == ~0ULL; }
static size_t last_span;
static void dma_unmap_page(struct device *d, dma_addr_t a, size_t n, int dir)
{ (void)d; (void)dir; assert(a >> 42 == 1); last_span = n; live--; }
#include "body.c"

int main(void)
{
    struct pci_dev gpu = {};
    enum { PAGES = 3 };
    const size_t bytes = PAGES * PAGE_SIZE, per = PAGE_SIZE / 4096;
    u64 out[PAGES * 16];
    u8 *cpu = aligned_alloc(PAGE_SIZE, bytes), *other = aligned_alloc(PAGE_SIZE, bytes);

    assert(cpu && other);
    /* scattered pages: every 4 KiB has the DMA address of its kernel page plus the offset */
    assert(!nv_rs_uvm_dma_map_buffer(&gpu, cpu, bytes, false, out));
    assert(live == PAGES && gpu.dev.references == 1);
    for (size_t i = 0; i < PAGES * per; i++)
        assert(out[i] == dma_of(cpu + i / per * PAGE_SIZE) + i % per * 4096);
    /* one range */
    assert(!nv_rs_uvm_dma_map_buffer(&gpu, other, bytes, true, out) && out[0] == dma_of(other));
    assert(live == PAGES + 1);
    /* each free undoes its own mapping only */
    nv_rs_uvm_free_pages_exact((size_t)other, bytes);
    assert(frees == 1 && live == PAGES && last_span == bytes);
    nv_rs_uvm_dma_unmap_buffer(out);
    assert(live == PAGES);
    nv_rs_uvm_free_owned_sysmem(cpu);
    assert(!live && !gpu.dev.references && last_span == PAGE_SIZE);
    nv_rs_uvm_free_pages_exact(0, 0);
    nv_rs_uvm_free_owned_sysmem(NULL);

    /* a failure in the middle leaves nothing mapped */
    cpu = aligned_alloc(PAGE_SIZE, bytes);
    fail_at = made + 2;
    assert(nv_rs_uvm_dma_map_buffer(&gpu, cpu, bytes, false, out) == -EIO && !live && !gpu.dev.references);
    fail_at = -1;
    bounced = true;
    assert(nv_rs_uvm_dma_map_buffer(&gpu, cpu, bytes, true, out) == -EIO && !live && !gpu.dev.references);
    bounced = false;
    assert(nv_rs_uvm_dma_map_buffer(&gpu, cpu, bytes - 1, true, out) == -EINVAL);
    /* no device: physical addresses, nothing recorded */
    assert(!nv_rs_uvm_dma_map_buffer(NULL, cpu, bytes, false, out) && out[0] == PFN_PHYS(page_to_pfn((void *)cpu)));
    nv_rs_uvm_free_owned_sysmem(cpu);
    assert(mappings.next == &mappings);
}
"""


class DmaPages(unittest.TestCase):
    def run_with(self, shift):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "body.c").write_text(re.sub(r'(?m)^#include .*$', "", SOURCE.read_text()))
            (tmp / "t.c").write_text(HARNESS)
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            f"-DPAGE_SHIFT={shift}", str(tmp / "t.c"), "-o", str(tmp / "t")], check=True)
            subprocess.run([str(tmp / "t")], check=True)

    def test_4k_pages(self):
        self.run_with(12)

    def test_64k_pages(self):
        self.run_with(16)

    def test_the_bridge_has_no_raw_physical_address(self):
        bridge = (ROOT / "kernel-open/uvm_bridge/uvm_bridge.c").read_text()
        self.assertIsNone(re.search(r"virt_to_phys|page_to_phys|PFN_PHYS|__pa\(", bridge))


if __name__ == "__main__":
    unittest.main()
