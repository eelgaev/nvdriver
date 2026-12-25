/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_CORE_PAGES_H
#define NV_RS_CORE_PAGES_H
/* The Rust core counts and indexes system memory in 4 KiB pages, the small page of the GPU MMU. The allocation
 * records of rmapi_node.c hold kernel pages, which can be larger (64 KiB on POWER9). The functions below take the
 * core's units and are the only place that converts; with 4 KiB kernel pages each one is a plain call. */
u32 nv_rs_core_alloc_pages(u64 count, u64 page, bool contiguous, u32 cache, u64 *token);
u32 nv_rs_core_alloc_rusd(u32 gpu_id, u64 count, u64 *token_out, u64 *dma_out);
u32 nv_rs_core_lock_user_pages(u64 address, u64 count, bool writable, u64 *token);
u32 nv_rs_core_user_map(u64 token, u64 page_index, u32 page_offset, u64 *address);
u32 nv_rs_core_match_offset(u64 token, u64 address, u64 *page_index);
u32 nv_rs_core_add_context(s32 descriptor, u32 protection, u64 token, u64 page_index, u32 caching, u64 area_size);
u32 nv_rs_core_page_structs(u64 token, struct page **out, u32 *count);
u32 nv_rs_core_page_dma(u32 gpu_id, u64 token, u64 page_index, u64 *dma_out);
u32 nv_rs_core_page_dma_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out);
u32 nv_rs_core_page_dma_peek_batch(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dmas_out);
u32 nv_rs_core_dma_single_seg(u32 gpu_id, u64 token, u64 start_page, u64 count, u64 *dma_base_out);
#endif
