//! The GV100 non-replayable fault buffer (queue 0) while a stock nvidia-uvm owns page faults.
//!
//! Volta copy engines and host report MMU faults here instead of replaying them. Stock UVM asks
//! RM for those packets through `nvUvmInterfaceGetNonReplayableFaults` and services them, so RM
//! has to own a real ring for the time UVM is registered. RM keeps every packet UVM would drop:
//! faults of other engines are fatal, and a channel UVM never retained is not UVM's to recover.
//!
//! Registers: `NV_PFB_PRI_MMU_FAULT_BUFFER_*(0)` in `pri_mmu_hub.ref.txt` (GV100) of NVIDIA's
//! open-gpu-doc. Not run on hardware yet.
use super::fault_packet::{FaultPacket, InstAperture, ENTRY_BYTES};
use super::replayable_faults::{
    disable_fault_buffer, enable_fault_buffer, read_queue_put, write_queue_get,
};
use crate::gpu::registers::RegisterIo;
use core::sync::atomic::{fence, Ordering};
use nv_rs_abi::NvStatus;

/// `NV_PFB_PRI_MMU_NON_REPLAY_FAULT_BUFFER`.
pub const QUEUE: u32 = 0;

/// `NV_PFAULT_MMU_ENG_ID_CE0..=CE8`.
const ENGINE_CE: core::ops::RangeInclusive<u16> = 15..=23;
/// `NV_PFAULT_MMU_ENG_ID_HOST0..=HOST13`.
const ENGINE_HOST: core::ops::RangeInclusive<u16> = 32..=45;

/// Whether stock UVM services a non-replayable fault of this packet's engine at all.
pub fn serviceable_engine(packet: &FaultPacket) -> bool {
    ENGINE_CE.contains(&packet.engine_id) || ENGINE_HOST.contains(&packet.engine_id)
}

/// The instance block address of a faulting channel in video memory. The live GV100 path puts
/// every instance block there, so any other aperture is not one of its channels.
pub fn channel_instance(packet: &FaultPacket) -> Option<u64> {
    (packet.inst_aperture == InstAperture::Video && packet.inst_ptr != 0).then_some(packet.inst_ptr)
}

/// The coherent memory behind the ring. The hardware writes it at any time, so an implementation
/// uses volatile accesses.
pub trait RingMemory {
    fn entries(&self) -> u32;
    fn read(&self, slot: u32, word: u32) -> u32;
    fn write(&mut self, slot: u32, word: u32, value: u32);
}

/// What one [`Ring::drain`] took out of the hardware ring.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Drained {
    pub packets: u32,
    /// The hardware dropped faults because the ring was full.
    pub overflow: bool,
}

/// The software side of the enabled ring. The caller owns the ring memory and passes it in.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Ring {
    get: u32,
    entries: u32,
}

impl Ring {
    /// Enables queue 0 on `ring`, which is zeroed coherent memory at bus address `phys`.
    pub fn enable(
        io: &mut impl RegisterIo,
        ring: &impl RingMemory,
        phys: u64,
    ) -> Result<Self, NvStatus> {
        let entries = ring.entries();
        enable_fault_buffer(io, QUEUE, phys, entries)?;
        match Self::adopt(io, ring, entries) {
            Ok(owner) => Ok(owner),
            Err(st) => {
                let _ = disable_fault_buffer(io, QUEUE);
                Err(st)
            }
        }
    }

    /// `GET` was set to 0. A `PUT` left over from an earlier owner has no packet behind it, and
    /// would report a pending fault for ever.
    fn adopt(
        io: &mut impl RegisterIo,
        ring: &impl RingMemory,
        entries: u32,
    ) -> Result<Self, NvStatus> {
        let put = read_queue_put(io, QUEUE)?.index;
        if put >= entries {
            return Err(NvStatus(0x40)); // NV_ERR_INVALID_STATE
        }
        let mut get = 0;
        if put != 0 && !valid(ring, 0) {
            write_queue_get(io, QUEUE, put, true)?;
            get = put;
        }
        Ok(Self { get, entries })
    }

    /// Disables queue 0. The caller frees the ring memory afterwards.
    pub fn disable(self, io: &mut impl RegisterIo) -> Result<(), NvStatus> {
        disable_fault_buffer(io, QUEUE)
    }

    /// Bytes stock UVM needs for its copy of the ring.
    pub const fn bytes(&self) -> u32 {
        self.entries * ENTRY_BYTES as u32
    }

    /// Hands every valid packet to `take` in arrival order, clears its slot and gives the slots
    /// back to the hardware. At most one ring of packets per call.
    ///
    /// `GET` moves only after the slots are clear, so the hardware never writes a slot this
    /// function still reads.
    pub fn drain(
        &mut self,
        io: &mut impl RegisterIo,
        ring: &mut impl RingMemory,
        mut take: impl FnMut(&[u32; 8]),
    ) -> Result<Drained, NvStatus> {
        if ring.entries() != self.entries {
            return Err(NvStatus::INVALID_ARGUMENT);
        }
        let status = read_queue_put(io, QUEUE)?;
        if status.index >= self.entries {
            return Err(NvStatus(0x40)); // NV_ERR_INVALID_STATE, also a GPU that fell off the bus
        }
        let mut packets = 0;
        let mut index = self.get;
        while packets < self.entries && valid(ring, index) {
            // The valid bit is written last: read the rest of the packet only after it.
            fence(Ordering::Acquire);
            let mut words = [0u32; 8];
            for (word, value) in (0..).zip(words.iter_mut()) {
                *value = ring.read(index, word);
                ring.write(index, word, 0);
            }
            take(&words);
            packets += 1;
            index = if index + 1 == self.entries {
                0
            } else {
                index + 1
            };
        }
        if packets != 0 || status.overflow || status.getptr_corrupted {
            fence(Ordering::SeqCst);
            write_queue_get(io, QUEUE, index, status.overflow || status.getptr_corrupted)?;
            self.get = index;
        }
        Ok(Drained {
            packets,
            overflow: status.overflow,
        })
    }
}

fn valid(ring: &impl RingMemory, slot: u32) -> bool {
    ring.read(slot, 7) >> 31 != 0
}

#[cfg(test)]
#[path = "non_replayable_tests.rs"]
mod tests;
