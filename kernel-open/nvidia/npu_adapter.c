// SPDX-License-Identifier: MIT
/* The links between a GPU and a POWER9 CPU, which the firmware shows as PCI devices of their own. The kernel knows
 * which of them belong to a GPU; what their registers mean is in src/nvidia/src/gpu/npu2.rs. */
#include "npu_adapter.h"

#ifdef NV_RS_HAVE_PNV_NPU
#include <asm/pci.h>

extern bool nv_rs_npu_link_parse(u32 header, u32 link_word, u8 *link, bool *gpu_found, bool *dl_out_of_reset);

/* [S] 550.54.15 nv-ibmnpu.c: indices count up from 0 to the first one without a device, and no reference is dropped. */
int nv_rs_npu_check(struct pci_dev *gpu)
{
    struct pci_dev *npu;
    bool may_be_up = false;
    int count;

    for (count = 0; count < 6 && (npu = pnv_pci_get_npu_dev(gpu, count)); count++) {
        int cap = pci_find_capability(npu, PCI_CAP_ID_VNDR);
        u32 header, word;
        bool gpu_found, dl_out_of_reset;
        u8 link;

        /* The status word at cap + 4 is left alone: reading it would run a step of a procedure. */
        if (!cap || pci_read_config_dword(npu, cap, &header) || pci_read_config_dword(npu, cap + 12, &word) ||
            !nv_rs_npu_link_parse(header, word, &link, &gpu_found, &dl_out_of_reset)) {
            dev_warn(&gpu->dev, "nvdriver: NVLink to the CPU at %s: unknown capability\n", pci_name(npu));
            may_be_up = true;
            continue;
        }
        dev_info(&gpu->dev, "nvdriver: NVLink %u to the CPU at %s: GPU %s, data link %s\n", link, pci_name(npu),
                 gpu_found ? "found" : "not found", dl_out_of_reset ? "out of reset" : "in reset");
        may_be_up |= dl_out_of_reset;
    }
    /* Bringing the GPU up resets its engines, which must not happen under a live link. The firmware puts a link back
     * into reset at boot and when the GPU's slot is reset, not when a driver is unloaded. */
    if (may_be_up) {
        dev_err(&gpu->dev, "nvdriver: refusing this GPU, untouched: another driver has used its NVLinks to the CPU. Boot without loading that driver\n");
        return -EBUSY;
    }
    if (count)
        dev_warn(&gpu->dev, "nvdriver: %d NVLinks to the CPU are not used: this driver cannot train them. All NVLink stays off, system memory goes over PCIe, and there is no ATS\n",
                 count);
    return 0;
}
#else
int nv_rs_npu_check(struct pci_dev *gpu)
{
    if (!IS_ENABLED(CONFIG_PPC_POWERNV))
        return 0;
    dev_err(&gpu->dev, "nvdriver: refusing this GPU, untouched: this kernel cannot tell whether its NVLinks to the CPU are up\n");
    return -EOPNOTSUPP;
}
#endif
