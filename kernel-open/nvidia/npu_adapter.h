/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_NPU_ADAPTER_H
#define NV_RS_NPU_ADAPTER_H
#include <linux/pci.h>

/* Logs the NVLinks between this GPU and a POWER9, which the driver does not use. Fails when one of them may be up.
 * Reads config space only and starts nothing on the links. */
int nv_rs_npu_check(struct pci_dev *gpu);
#endif
