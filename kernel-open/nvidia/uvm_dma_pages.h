/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_UVM_DMA_PAGES_H
#define NV_RS_UVM_DMA_PAGES_H

#include <linux/types.h>

struct pci_dev;

int nv_rs_uvm_dma_map_buffer(struct pci_dev *pdev, const void *cpu, size_t bytes, bool contiguous, u64 *out);
void nv_rs_uvm_dma_unmap_buffer(const void *cpu);
void nv_rs_uvm_free_owned_sysmem(void *cpu);
void nv_rs_uvm_free_pages_exact(size_t cpu, size_t bytes);

#endif
