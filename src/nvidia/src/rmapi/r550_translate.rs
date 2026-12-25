//! Lets 550.54.15 userspace talk to this driver's 580.178.04 RM interface.
//!
//! The RM control and allocation bodies here read and write the 580 structures. NVIDIA grew many of
//! them after 550, so a 550 caller's block is converted to the 580 layout before the request runs and
//! the reply is converted back. The byte runs in `r550_tables` are generated from the member offsets of
//! the MIT-licensed open-gpu-kernel-modules headers of both releases. Members that exist only in 580 are
//! zero on the way in and dropped on the way out.
//!
//! A control whose 550 layout differs and has no translation is refused. So are the privileged
//! controls outside the open headers: their layouts can't be compared, and one that changes a limit must
//! not run on a guess. Nothing here has run against 550 userspace on hardware yet.

use crate::rmapi::escape as escape_numbers;
use crate::rmapi::r550_tables::{ALLOCATIONS, CONTROLS, ESCAPES, REFUSED, RUNS};
use crate::rmapi::{abi, client, r620_translate};
use core::sync::atomic::{AtomicBool, Ordering};

/// The one 550 release whose layouts were compared.
pub const VERSION: &[u8] = b"550.54.15";
/// `RM_USER_SHARED_DATA`: userspace reads this page directly, in its own release's layout.
const CLASS_USER_SHARED_DATA: u32 = 0xde;
/// `NVA084_KERNEL_HOST_VGPU_DEVICE`.
const CLASS_HOST_VGPU_DEVICE: u32 = 0xa084;

/// Set once a caller negotiated [`VERSION`], so that other hosts skip the per-request lookup.
static SEEN: AtomicBool = AtomicBool::new(false);

pub fn note_version(version: &[u8]) {
    if version == VERSION {
        SEEN.store(true, Ordering::Release);
    }
}

/// Whether a 550 caller can exist: one negotiated it, or `driver_version` names it.
pub fn in_use() -> bool {
    if SEEN.load(Ordering::Acquire) {
        return true;
    }
    let mut buf = [0u8; 64];
    let len = client::copy_configured_driver_version(&mut buf);
    buf.get(..len) == Some(VERSION)
}

/// `count` copies of `len` bytes between `old` and `new`, each a step further.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Run {
    pub old: u16,
    pub new: u16,
    pub len: u16,
    pub count: u16,
    pub old_step: u16,
    pub new_step: u16,
}

/// A structure's sizes in both releases and its runs in `RUNS`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Layout {
    pub id: u32,
    pub old_size: u32,
    pub new_size: u32,
    pub first: u16,
    pub runs: u16,
}

/// What to do with a 550 caller's block.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Plan {
    /// Both releases use the same layout, or the size is wrong and the normal path refuses it.
    Same,
    Translate(&'static Layout),
    Refuse,
}

fn find(table: &'static [Layout], id: u32) -> Option<&'static Layout> {
    table.iter().find(|layout| layout.id == id)
}

/// The plan for a 550 caller's request `number` (`RM_CONTROL` or `RM_ALLOC`) on command or class `id`.
pub fn request(number: u32, id: u32, size: u32) -> Plan {
    let plan = match number {
        escape_numbers::RM_CONTROL => control(id, size),
        escape_numbers::RM_ALLOC => allocation(id),
        _ => Plan::Same,
    };
    // The tables lead to the 580 interface; under the 615 one every changed block is refused.
    match plan {
        Plan::Translate(_) if abi::current() != abi::Abi::R580 => Plan::Refuse,
        plan => plan,
    }
}

/// The layout a plan named, looked up again by the numbers the C side carries.
pub fn layout(number: u32, id: u32) -> Option<&'static Layout> {
    match number {
        escape_numbers::RM_CONTROL => find(&CONTROLS, id),
        escape_numbers::RM_ALLOC => match allocation(id) {
            Plan::Translate(layout) => Some(layout),
            _ => None,
        },
        _ => find(&ESCAPES, number),
    }
}

pub fn control(cmd: u32, size: u32) -> Plan {
    if REFUSED.contains(&cmd) || (cmd >> 16 != 0 && abi::gss_legacy_privileged(cmd)) {
        return Plan::Refuse;
    }
    match find(&CONTROLS, cmd) {
        Some(layout) if layout.old_size == size => Plan::Translate(layout),
        // The 580 size from a 550 caller: running it would answer in the wrong layout.
        Some(_) => Plan::Refuse,
        None => Plan::Same,
    }
}

/// `NV50VAIO_CHANNELDMA_ALLOCATION_PARAMETERS` classes: the display core, window and "any" channels.
const fn is_display_dma_class(class: u32) -> bool {
    class >> 8 >= 0xc3 && class >> 8 <= 0xcb && matches!(class & 0xff, 0x7b | 0x7d | 0x7e | 0x7f)
}

pub fn allocation(class: u32) -> Plan {
    if matches!(class, CLASS_USER_SHARED_DATA | CLASS_HOST_VGPU_DEVICE)
        || is_display_dma_class(class)
    {
        return Plan::Refuse;
    }
    let id = if r620_translate::is_channel_alloc_class(class) {
        0xc36f
    } else {
        class
    };
    find(&ALLOCATIONS, id).map_or(Plan::Same, Plan::Translate)
}

/// The layout of an ioctl block whose size only 550 uses. The size alone tells the releases apart.
pub fn escape(number: u32, size: usize) -> Option<&'static Layout> {
    find(&ESCAPES, number).filter(|layout| layout.old_size as usize == size)
}

/// Calls `copy(old offset, new offset)` for each byte both layouts have.
fn each_byte(layout: &Layout, mut copy: impl FnMut(usize, usize)) {
    let first = usize::from(layout.first);
    for run in RUNS.iter().skip(first).take(usize::from(layout.runs)) {
        for step in 0..usize::from(run.count) {
            let old = usize::from(run.old) + step * usize::from(run.old_step);
            let new = usize::from(run.new) + step * usize::from(run.new_step);
            for byte in 0..usize::from(run.len) {
                copy(old + byte, new + byte);
            }
        }
    }
}

/// Fills the 580 block `new` from the caller's `old`; members only 580 has become zero.
#[must_use]
pub fn encode(layout: &Layout, old: &[u8], new: &mut [u8]) -> bool {
    if old.len() != layout.old_size as usize || new.len() != layout.new_size as usize {
        return false;
    }
    for byte in new.iter_mut() {
        *byte = core::hint::black_box(0);
    }
    each_byte(layout, |from, to| {
        if let (Some(source), Some(target)) = (old.get(from), new.get_mut(to)) {
            *target = core::hint::black_box(*source);
        }
    });
    true
}

/// Writes the 580 reply `new` back into the caller's `old`; bytes 580 no longer has keep their value.
#[must_use]
pub fn decode(layout: &Layout, new: &[u8], old: &mut [u8]) -> bool {
    if old.len() != layout.old_size as usize || new.len() != layout.new_size as usize {
        return false;
    }
    each_byte(layout, |to, from| {
        if let (Some(source), Some(target)) = (new.get(from), old.get_mut(to)) {
            *target = core::hint::black_box(*source);
        }
    });
    true
}

#[cfg(test)]
#[path = "r550_translate_tests.rs"]
mod tests;
