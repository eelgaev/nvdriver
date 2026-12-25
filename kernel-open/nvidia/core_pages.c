// SPDX-License-Identifier: MIT
#include <linux/mm.h>
#include <linux/types.h>
#include "core_pages.h"

#define CORE_PAGE_SHIFT 12
#define CORE_PAGE_SIZE (1ULL << CORE_PAGE_SHIFT)
#define CORE_ORDER (PAGE_SHIFT - CORE_PAGE_SHIFT) /* log2 of the core pages in a kernel page */
#define CORE_INDEX_MASK ((1ULL << CORE_ORDER) - 1)

#define STATUS_INVALID_ARGUMENT 0x1f
#define STATUS_NOT_SUPPORTED 0x56

/* rmapi_node.c, in kernel pages */
u32 nv_rs_rmapi_os_alloc_pages(u64 count, u64 page, bool contiguous, u32 cache, u64 *token);
u32 nv_rs_rmapi_os_alloc_rusd(u32 gpu_id, u64 count, u64 *token_out, u64 *dma_out);
u32 nv_rs_rmapi_os_lock_user_pages(u64 address, u64 count, bool writable, u64 *token);
u32 nv_rs_rmapi_os_user_map(u64 token, u64 page_index, u32 page_offset, u64 *address);
u32 nv_rs_rmapi_os_match_offset(u64 token, u64 address, u64 *page_index);
u32 nv_rs_rmapi_os_add_context(s32 descriptor, u32 protection, u64 token, u64 page_index, u32 caching, u64 area_size);
u32 nv_rs_rmapi_os_page_structs(u64 token, struct page **out, u32 *count);
u32 nv_rs_rmapi_os_page_dma(u32 gpu_id, u64 token, u64 page_index, u64 *dma_out);
u32 nv_rs_rmapi_os_page_dma_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out);
u32 nv_rs_rmapi_os_page_dma_peek_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out);
u32 nv_rs_rmapi_os_dma_single_seg(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dma_base_out);

static u64 kernel_pages(u64 count)
{
	return (count >> CORE_ORDER) + ((count & CORE_INDEX_MASK) != 0);
}

/* Byte offset of a core page in its kernel page */
static u64 offset_in_kernel_page(u64 index)
{
	return (index & CORE_INDEX_MASK) << CORE_PAGE_SHIFT;
}

/* The kernel pages that hold the core pages [start, start + count), count != 0 */
static bool kernel_range(u64 start, u64 count, u64 *first, u64 *pages)
{
	if (!count || start > U64_MAX - (count - 1))
		return false;
	*first = start >> CORE_ORDER;
	*pages = ((start + (count - 1)) >> CORE_ORDER) - *first + 1;
	return true;
}

u32 nv_rs_core_alloc_pages(u64 count, u64 page, bool contiguous, u32 cache, u64 *token)
{
	if (page != CORE_PAGE_SIZE)
		return STATUS_NOT_SUPPORTED;
	return nv_rs_rmapi_os_alloc_pages(kernel_pages(count), PAGE_SIZE, contiguous, cache, token);
}

u32 nv_rs_core_alloc_rusd(u32 gpu_id, u64 count, u64 *token_out, u64 *dma_out)
{
	return nv_rs_rmapi_os_alloc_rusd(gpu_id, kernel_pages(count), token_out, dma_out);
}

/* As the open layer, a range has to start on a kernel page. */
u32 nv_rs_core_lock_user_pages(u64 address, u64 count, bool writable, u64 *token)
{
	if (CORE_ORDER && (address & ~PAGE_MASK))
		return STATUS_NOT_SUPPORTED;
	return nv_rs_rmapi_os_lock_user_pages(address, kernel_pages(count), writable, token);
}

u32 nv_rs_core_user_map(u64 token, u64 page_index, u32 page_offset, u64 *address)
{
	if (page_offset >= CORE_PAGE_SIZE)
		return STATUS_INVALID_ARGUMENT;
	return nv_rs_rmapi_os_user_map(token, page_index >> CORE_ORDER,
				       (u32)offset_in_kernel_page(page_index) + page_offset, address);
}

u32 nv_rs_core_match_offset(u64 token, u64 address, u64 *page_index)
{
	u64 in_page = address & ~PAGE_MASK & ~(CORE_PAGE_SIZE - 1);
	u32 rc = nv_rs_rmapi_os_match_offset(token, address - in_page, page_index);

	if (!rc)
		*page_index = (*page_index << CORE_ORDER) + (in_page >> CORE_PAGE_SHIFT);
	return rc;
}

/* The later mmap starts on the kernel page that holds `page_index`. */
u32 nv_rs_core_add_context(s32 descriptor, u32 protection, u64 token, u64 page_index, u32 caching, u64 area_size)
{
	return nv_rs_rmapi_os_add_context(descriptor, protection, token, page_index >> CORE_ORDER, caching,
					  PAGE_ALIGN(offset_in_kernel_page(page_index) + area_size));
}

/* The caller expects one `struct page` for each 4 KiB. */
u32 nv_rs_core_page_structs(u64 token, struct page **out, u32 *count)
{
	return CORE_ORDER ? STATUS_NOT_SUPPORTED : nv_rs_rmapi_os_page_structs(token, out, count);
}

u32 nv_rs_core_page_dma(u32 gpu_id, u64 token, u64 page_index, u64 *dma_out)
{
	u32 rc = nv_rs_rmapi_os_page_dma(gpu_id, token, page_index >> CORE_ORDER, dma_out);

	if (!rc)
		*dma_out += offset_in_kernel_page(page_index);
	return rc;
}

typedef u32 batch_fn(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out);

static u32 batch(batch_fn *lookup, u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out)
{
	u64 first, pages, i;
	u32 rc;

	if (!CORE_ORDER)
		return lookup(gpu_id, token, start_page, count, dmas_out);
	if (!dmas_out || !kernel_range(start_page, count, &first, &pages))
		return STATUS_INVALID_ARGUMENT;
	rc = lookup(gpu_id, token, first, pages, dmas_out);
	if (rc)
		return rc;
	/* Spread from the end: the kernel page of entry i is stored at or before i. */
	for (i = count; i-- > 0;)
		dmas_out[i] = dmas_out[((start_page + i) >> CORE_ORDER) - first] +
			      offset_in_kernel_page(start_page + i);
	return 0;
}

u32 nv_rs_core_page_dma_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out)
{
	return batch(nv_rs_rmapi_os_page_dma_batch, gpu_id, token, start_page, count, dmas_out);
}

u32 nv_rs_core_page_dma_peek_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out)
{
	return batch(nv_rs_rmapi_os_page_dma_peek_batch, gpu_id, token, start_page, count, dmas_out);
}

u32 nv_rs_core_dma_single_seg(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dma_base_out)
{
	u64 first, pages;
	u32 rc;

	if (!kernel_range(start_page, count, &first, &pages))
		return STATUS_INVALID_ARGUMENT;
	rc = nv_rs_rmapi_os_dma_single_seg(gpu_id, token, first, pages, dma_base_out);
	if (!rc)
		*dma_base_out += offset_in_kernel_page(start_page);
	return rc;
}
