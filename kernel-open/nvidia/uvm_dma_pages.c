// SPDX-License-Identifier: MIT
/* DMA mappings of the memory the UVM bridge gives the GPU: channel USERD and GPFIFO, and nvUvmInterfaceMemoryAllocSys.
 *
 * A physical address is a bus address only where nothing translates. Behind an IOMMU, and on POWER, the GPU reaches
 * a page only at the address dma_map_page gives; there a raw physical address stops the bus (EEH). Whoever frees the
 * memory, the bridge or the core, unmaps it first by its CPU address. */
#include <linux/dma-mapping.h>
#include <linux/export.h>
#include <linux/list.h>
#include <linux/mm.h>
#include <linux/mutex.h>
#include <linux/pci.h>
#include <linux/slab.h>
#include <linux/vmalloc.h>
#include "uvm_dma_pages.h"

#define CORE_PAGE_SIZE 4096

/* uvm_node.c */
bool nv_rs_uvm_dma_maps_directly(struct device *dev, u64 phys);

struct mapping {
	struct list_head link;
	struct device *dev;
	const void *cpu;
	size_t span;  /* bytes of each DMA mapping */
	size_t count; /* DMA mappings made */
	dma_addr_t dma[];
};

static DEFINE_MUTEX(mappings_lock);
static LIST_HEAD(mappings);

static void release(struct mapping *map)
{
	while (map->count)
		dma_unmap_page(map->dev, map->dma[--map->count], map->span, DMA_BIDIRECTIONAL);
	put_device(map->dev);
	kvfree(map);
}

/* Maps `bytes` (whole kernel pages) at `cpu` for `pdev`. `contiguous`: memory of alloc_pages_exact, which gets one DMA
 * range, and out[0] its start. Otherwise vmalloc memory, and `out` gets the address of every 4 KiB. Without a device
 * the addresses are the physical ones. */
int nv_rs_uvm_dma_map_buffer(struct pci_dev *pdev, const void *cpu, size_t bytes, bool contiguous, u64 *out)
{
	size_t span = contiguous ? bytes : PAGE_SIZE;
	struct mapping *map;
	size_t i, k, count;

	if (!cpu || !out || !bytes || (bytes & ~PAGE_MASK))
		return -EINVAL;
	count = bytes / span;
	map = kvzalloc(struct_size(map, dma, count), GFP_KERNEL);
	if (!map)
		return -ENOMEM;
	map->dev = pdev ? get_device(&pdev->dev) : NULL;
	map->cpu = cpu;
	map->span = span;
	for (i = 0; i < count; i++) {
		const u8 *at = (const u8 *)cpu + i * span;
		struct page *page = contiguous ? virt_to_page(at) : vmalloc_to_page(at);
		u64 address = (u64)PFN_PHYS(page_to_pfn(page));

		if (map->dev) {
			/* A bounced page would show the GPU a copy that nothing keeps up to date. */
			if (!nv_rs_uvm_dma_maps_directly(map->dev, address + span - PAGE_SIZE))
				goto fail;
			map->dma[i] = dma_map_page(map->dev, page, 0, span, DMA_BIDIRECTIONAL);
			if (dma_mapping_error(map->dev, map->dma[i]))
				goto fail;
			map->count++;
			address = map->dma[i];
		}
		if (contiguous)
			out[0] = address;
		else
			for (k = 0; k < PAGE_SIZE / CORE_PAGE_SIZE; k++)
				out[i * (PAGE_SIZE / CORE_PAGE_SIZE) + k] = address + k * CORE_PAGE_SIZE;
	}
	if (!map->dev) {
		kvfree(map);
		return 0;
	}
	mutex_lock(&mappings_lock);
	list_add(&map->link, &mappings);
	mutex_unlock(&mappings_lock);
	return 0;
fail:
	dev_err_ratelimited(map->dev, "nvidia_rs: the GPU cannot reach %zu bytes of UVM memory by DMA\n", bytes);
	release(map);
	return -EIO;
}
EXPORT_SYMBOL(nv_rs_uvm_dma_map_buffer);

/* Before the memory at `cpu` is freed, and after the GPU stopped using it. */
void nv_rs_uvm_dma_unmap_buffer(const void *cpu)
{
	struct mapping *map, *found = NULL;

	if (!cpu)
		return;
	mutex_lock(&mappings_lock);
	list_for_each_entry(map, &mappings, link) {
		if (map->cpu == cpu) {
			found = map;
			list_del(&map->link);
			break;
		}
	}
	mutex_unlock(&mappings_lock);
	if (found)
		release(found);
}
EXPORT_SYMBOL(nv_rs_uvm_dma_unmap_buffer);

void nv_rs_uvm_free_owned_sysmem(void *cpu)
{
	nv_rs_uvm_dma_unmap_buffer(cpu);
	kvfree(cpu);
}
EXPORT_SYMBOL(nv_rs_uvm_free_owned_sysmem);

void nv_rs_uvm_free_pages_exact(size_t cpu, size_t bytes)
{
	if (!cpu || !bytes)
		return;
	nv_rs_uvm_dma_unmap_buffer((const void *)cpu);
	free_pages_exact((void *)cpu, bytes);
}
EXPORT_SYMBOL(nv_rs_uvm_free_pages_exact);
