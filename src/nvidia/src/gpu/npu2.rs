//! Config-space protocol of a POWER9 NVLink as the system firmware shows it: one emulated PCI device per link, whose
//! vendor capability names the link and runs the link procedures.
//! Source: OPAL/skiboot `doc/nvlink.rst` (Apache-2.0), "Vendor Specific Capabilities".
//!
//! Only [`LinkInfo::parse`] is used on hardware so far. [`run`] has no caller in the driver: the GPU's credits towards
//! the POWER9, its hub setting for system memory and the data-link writes between the procedures have no public source.
use nv_rs_abi::NvStatus;

/// Offsets from the start of the capability.
pub const STATUS: u16 = 4;
pub const CONTROL: u16 = 8;
pub const LINK: u16 = 12;

const IN_PROGRESS: u32 = 1 << 31;
const COMPLETE: u32 = 1 << 30;

/// The firmware ends a procedure after a second; this is the bound for a firmware that does not.
const MAX_POLLS: u32 = 2000;

/// What a link device says about itself. Reading it starts nothing, unlike a read of [`STATUS`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LinkInfo {
    pub link: u8,
    /// The firmware found the PCIe device of the GPU at the other end.
    pub gpu_found: bool,
    /// The data link layer is out of reset.
    pub dl_out_of_reset: bool,
}

impl LinkInfo {
    /// `header` is the first word of the capability, `link` the one at [`LINK`].
    pub fn parse(header: u32, link: u32) -> Option<Self> {
        if header & 0xff != 0x09 || header >> 24 != 0x02 || link == u32::MAX {
            return None;
        }
        Some(Self {
            link: link as u8,
            gpu_found: link & (1 << 8) != 0,
            dl_out_of_reset: link & (1 << 9) != 0,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u32)]
pub enum Procedure {
    Abort = 0,
    Nop = 1,
    PhyReset = 4,
    TxZcal = 5,
    RxDccal = 6,
    TxRxcalEnable = 7,
    TxRxcalDisable = 8,
    RxTraining = 9,
    NpuReset = 10,
    PhyPreterminate = 11,
    PhyTerminated = 12,
    CheckCredits = 13,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    /// The firmware asks to run the procedure again.
    Transient,
    Permanent,
    Aborted,
    Unsupported,
    /// Neither complete nor failed within [`MAX_POLLS`]; it was aborted.
    TimedOut,
    /// The device does not answer or answers outside the protocol.
    Lost,
    Config(NvStatus),
}

/// 32-bit config accesses at offsets from the start of the capability. The firmware refuses shorter ones.
pub trait NpuConfig {
    fn read32(&mut self, offset: u16) -> Result<u32, NvStatus>;
    fn write32(&mut self, offset: u16, value: u32) -> Result<(), NvStatus>;
}

/// Runs one procedure to its end. The firmware works on it only while its status is read, so `wait_1ms` must not
/// sleep for long.
pub fn run<C: NpuConfig>(
    config: &mut C,
    procedure: Procedure,
    mut wait_1ms: impl FnMut(),
) -> Result<(), Failure> {
    config
        .write32(CONTROL, procedure as u32)
        .map_err(Failure::Config)?;
    for _ in 0..MAX_POLLS {
        let status = config.read32(STATUS).map_err(Failure::Config)?;
        if status == u32::MAX {
            return Err(Failure::Lost);
        }
        if status & COMPLETE != 0 {
            return match status & 0xf {
                0 => Ok(()),
                1 => Err(Failure::Transient),
                2 => Err(Failure::Permanent),
                3 => Err(Failure::Aborted),
                4 => Err(Failure::Unsupported),
                _ => Err(Failure::Lost),
            };
        }
        if status & IN_PROGRESS == 0 {
            return Err(Failure::Lost);
        }
        wait_1ms();
    }
    config
        .write32(CONTROL, Procedure::Abort as u32)
        .map_err(Failure::Config)?;
    Err(Failure::TimedOut)
}

#[cfg(test)]
#[path = "npu2_tests.rs"]
mod tests;
