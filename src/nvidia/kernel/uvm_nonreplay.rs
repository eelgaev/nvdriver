//! Owner of the GV100 non-replayable fault buffer while a stock nvidia-uvm uses the bridge:
//! allocation, BAR0 access and the split between stock UVM and RM channel recovery. The ring
//! protocol is `nv_rs_core::uvm::non_replayable`.
//!
//! Every function runs under `nv_rs_rm_api_lock`. Recovery needs the node mutex, which must not
//! be taken here (stock UVM holds its VA space lock), so it is handed to a worker.
use crate::rmapi_engine::MAX_LIVE_GPUS;
use crate::uvm_interface_ffi::UvmInterfaceRegistry;
use core::ffi::c_void;
use core::ptr;
use nv_rs_abi::NvStatus;
use nv_rs_core::gpu::registers::RegisterIo;
use nv_rs_core::uvm::fault_packet::FaultPacket;
use nv_rs_core::uvm::non_replayable::{channel_instance, serviceable_engine, Ring, RingMemory};
use nv_rs_core::uvm::status;

unsafe extern "C" {
    fn nv_rs_uvm_alloc_fault_ring(
        gpu_id: u32,
        dma_out: *mut u64,
        cpu_out: *mut *mut c_void,
        dev_out: *mut *mut c_void,
        entries_out: *mut u32,
    ) -> i32;
    fn nv_rs_uvm_free_fault_ring(dev_ptr: *mut c_void, cpu_ptr: *mut c_void, dma_addr: u64);
    fn nv_rs_uvm_bar0_read32(bar0: usize, offset: u32) -> u32;
    fn nv_rs_uvm_bar0_write32(bar0: usize, offset: u32, value: u32);
    fn nv_rs_uvm_queue_channel_fault(gpu_id: u32, inst_ptr: u64, fault_va: u64);
    fn nv_rs_uvm_non_replayable_overflow(gpu_id: u32);
}

/// The BAR0 mapping stock UVM itself reads the fault registers through.
struct Bar0(usize);

impl RegisterIo for Bar0 {
    fn read32(&mut self, offset: u32) -> Result<u32, NvStatus> {
        // SAFETY: a live device's BAR0 mapping; the offsets are the fault buffer's.
        Ok(unsafe { nv_rs_uvm_bar0_read32(self.0, offset) })
    }

    fn write32(&mut self, offset: u32, value: u32) -> Result<(), NvStatus> {
        // SAFETY: as in `read32`.
        unsafe { nv_rs_uvm_bar0_write32(self.0, offset, value) };
        Ok(())
    }
}

/// The coherent allocation of `entries` packets at `cpu`, alive while this value is.
struct Memory {
    cpu: *mut u32,
    entries: u32,
}

impl RingMemory for Memory {
    fn entries(&self) -> u32 {
        self.entries
    }

    fn read(&self, slot: u32, word: u32) -> u32 {
        debug_assert!(slot < self.entries && word < 8);
        // SAFETY: the ring protocol keeps `slot` below `entries` and `word` below 8.
        unsafe { self.cpu.add((slot * 8 + word) as usize).read_volatile() }
    }

    fn write(&mut self, slot: u32, word: u32, value: u32) {
        debug_assert!(slot < self.entries && word < 8);
        // SAFETY: as in `read`.
        unsafe { self.cpu.add((slot * 8 + word) as usize).write_volatile(value) }
    }
}

struct Live {
    device: u64,
    gpu_id: u32,
    bar0: usize,
    dev: *mut c_void,
    cpu: *mut c_void,
    dma: u64,
    entries: u32,
    ring: Ring,
}

static mut LIVE: [Option<Live>; MAX_LIVE_GPUS] = [const { None }; MAX_LIVE_GPUS];

/// Enables the queue for `device` and returns the bytes stock UVM's copy of it takes.
///
/// # Safety
/// The caller holds `nv_rs_rm_api_lock`; `bar0` is the live BAR0 mapping of `gpu_id`.
#[inline(never)]
pub(crate) unsafe fn start(device: u64, gpu_id: u32, bar0: usize) -> Result<u32, NvStatus> {
    // SAFETY: serialised by the caller's lock.
    let table = unsafe { &mut *ptr::addr_of_mut!(LIVE) };
    if table.iter().flatten().any(|l| l.gpu_id == gpu_id) {
        return Err(status::INVALID_STATE);
    }
    let Some(slot) = table.iter_mut().find(|slot| slot.is_none()) else {
        return Err(status::INSUFFICIENT_RESOURCES);
    };
    let mut dma = 0;
    let mut cpu = ptr::null_mut();
    let mut dev = ptr::null_mut();
    let mut entries = 0;
    // SAFETY: plain out-pointers.
    if unsafe { nv_rs_uvm_alloc_fault_ring(gpu_id, &mut dma, &mut cpu, &mut dev, &mut entries) }
        != 0
    {
        return Err(status::NO_MEMORY);
    }
    let memory = Memory {
        cpu: cpu.cast(),
        entries,
    };
    match Ring::enable(&mut Bar0(bar0), &memory, dma) {
        Ok(ring) => {
            *slot = Some(Live {
                device,
                gpu_id,
                bar0,
                dev,
                cpu,
                dma,
                entries,
                ring,
            });
            Ok(ring.bytes())
        }
        Err(st) => {
            // SAFETY: a failed enable left the queue off.
            unsafe { nv_rs_uvm_free_fault_ring(dev, cpu, dma) };
            Err(st)
        }
    }
}

/// Disables and frees the queue of every device whose fault buffers stock UVM gave back.
///
/// # Safety
/// The caller holds `nv_rs_rm_api_lock`.
#[inline(never)]
pub(crate) unsafe fn stop_unheld(iface: &UvmInterfaceRegistry) {
    // SAFETY: serialised by the caller's lock.
    let table = unsafe { &mut *ptr::addr_of_mut!(LIVE) };
    for slot in table.iter_mut() {
        if let Some(live) = slot.take_if(|l| !iface.holds_fault_info(l.device)) {
            let _ = live.ring.disable(&mut Bar0(live.bar0));
            // SAFETY: the queue is off and its register read back, so the GPU no longer writes.
            unsafe { nv_rs_uvm_free_fault_ring(live.dev, live.cpu, live.dma) };
        }
    }
}

/// Moves the pending packets of channels stock UVM knows into `buffer` and sends the rest to
/// channel recovery. Returns the number of packets in `buffer`.
///
/// # Safety
/// The caller holds `nv_rs_rm_api_lock`; `buffer` holds the bytes [`start`] returned.
#[inline(never)]
pub(crate) unsafe fn copy_to_uvm(
    iface: &UvmInterfaceRegistry,
    device: u64,
    buffer: *mut [u32; 8],
) -> Result<u32, NvStatus> {
    // SAFETY: serialised by the caller's lock.
    let table = unsafe { &mut *ptr::addr_of_mut!(LIVE) };
    let Some(live) = table.iter_mut().flatten().find(|l| l.device == device) else {
        return Ok(0);
    };
    // The allocation stays until `stop_unheld`.
    let mut memory = Memory {
        cpu: live.cpu.cast(),
        entries: live.entries,
    };
    let gpu_id = live.gpu_id;
    let mut copied = 0usize;
    let drained = live.ring.drain(&mut Bar0(live.bar0), &mut memory, |words| {
        let packet = FaultPacket::decode(words);
        let known = channel_instance(&packet)
            .is_some_and(|instance| iface.device_retains_instance(device, instance));
        if !(known && serviceable_engine(&packet)) {
            // SAFETY: as this function.
            unsafe { recover(gpu_id, words) };
            return;
        }
        let slot = buffer.wrapping_add(copied).cast::<u32>();
        for (i, word) in words.iter().enumerate() {
            // SAFETY: at most one ring of packets, which `buffer` holds. Volatile keeps the
            // compiler from calling memcpy.
            unsafe { slot.add(i).write_volatile(*word) };
        }
        copied += 1;
    })?;
    if drained.overflow {
        // SAFETY: takes a scalar.
        unsafe { nv_rs_uvm_non_replayable_overflow(gpu_id) };
    }
    Ok(copied as u32)
}

/// Queues robust-channel recovery of the channel a fault packet names.
///
/// # Safety
/// None beyond the C side, which takes scalars and a spinlock.
pub(crate) unsafe fn recover(gpu_id: u32, words: &[u32; 8]) {
    let packet = FaultPacket::decode(words);
    // SAFETY: takes scalars.
    unsafe {
        nv_rs_uvm_queue_channel_fault(
            gpu_id,
            channel_instance(&packet).unwrap_or(0),
            packet.fault_addr,
        );
    }
}
