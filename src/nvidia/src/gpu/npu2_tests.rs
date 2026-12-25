//! Against a simulated link device that follows the documented protocol. It is not the firmware: passing here says
//! nothing about a real link.
extern crate std;
use super::*;

/// Works on a procedure only when the status is read, like the firmware.
struct Device {
    status: u32,
    control: u32,
    /// Status reads until the procedure ends.
    steps: u32,
    left: u32,
    result: u32,
    writes: std::vec::Vec<(u16, u32)>,
}

impl Device {
    fn new(steps: u32, result: u32) -> Self {
        Self {
            status: 0,
            control: 0,
            steps,
            left: 0,
            result,
            writes: std::vec::Vec::new(),
        }
    }
}

impl NpuConfig for Device {
    fn read32(&mut self, offset: u16) -> Result<u32, NvStatus> {
        match offset {
            STATUS => {
                if self.status & COMPLETE == 0 {
                    if self.left == 0 {
                        self.status = COMPLETE | self.result;
                    } else {
                        self.left -= 1;
                    }
                }
                Ok(self.status)
            }
            CONTROL => Ok(self.control),
            _ => Err(NvStatus(0xffff)),
        }
    }

    fn write32(&mut self, offset: u16, value: u32) -> Result<(), NvStatus> {
        self.writes.push((offset, value));
        if offset == CONTROL {
            if matches!(value, 0 | 1 | 4..=13) {
                self.status = IN_PROGRESS;
                self.control = value;
                self.left = self.steps;
            } else {
                self.status = COMPLETE | 4;
            }
        }
        Ok(())
    }
}

#[test]
fn a_procedure_is_started_once_and_polled_to_its_end() {
    let mut device = Device::new(7, 0);
    let mut waits = 0;
    assert_eq!(
        run(&mut device, Procedure::RxTraining, || waits += 1),
        Ok(())
    );
    assert_eq!(device.writes, [(CONTROL, 9)]);
    assert_eq!(waits, 7);
    // the end of one procedure must not be taken for the end of the next
    device.result = 2;
    assert_eq!(
        run(&mut device, Procedure::CheckCredits, || {}),
        Err(Failure::Permanent)
    );
}

#[test]
fn every_completion_code_has_its_own_failure() {
    for (code, failure) in [
        (1, Failure::Transient),
        (2, Failure::Permanent),
        (3, Failure::Aborted),
        (4, Failure::Unsupported),
        (9, Failure::Lost),
    ] {
        let mut device = Device::new(0, code);
        assert_eq!(run(&mut device, Procedure::PhyReset, || {}), Err(failure));
    }
}

#[test]
fn a_procedure_without_an_end_is_aborted() {
    let mut device = Device::new(u32::MAX, 0);
    assert_eq!(
        run(&mut device, Procedure::TxZcal, || {}),
        Err(Failure::TimedOut)
    );
    assert_eq!(device.writes, [(CONTROL, 5), (CONTROL, 0)]);
}

/// Every read gives the same word.
struct Stuck(u32);
impl NpuConfig for Stuck {
    fn read32(&mut self, _: u16) -> Result<u32, NvStatus> {
        Ok(self.0)
    }
    fn write32(&mut self, _: u16, _: u32) -> Result<(), NvStatus> {
        Ok(())
    }
}

#[test]
fn a_device_that_is_gone_or_never_started_is_not_success() {
    for word in [u32::MAX, 0] {
        assert_eq!(
            run(&mut Stuck(word), Procedure::Nop, || {}),
            Err(Failure::Lost)
        );
    }
}

#[test]
fn the_capability_names_the_link() {
    let header = 0x0210_0009;
    assert_eq!(
        LinkInfo::parse(header, 0x0000_0104),
        Some(LinkInfo {
            link: 4,
            gpu_found: true,
            dl_out_of_reset: false
        })
    );
    assert_eq!(
        LinkInfo::parse(header, 0x0000_0201),
        Some(LinkInfo {
            link: 1,
            gpu_found: false,
            dl_out_of_reset: true
        })
    );
    // another version, another capability, a device that is gone
    assert_eq!(LinkInfo::parse(0x0110_0009, 0x104), None);
    assert_eq!(LinkInfo::parse(0x0210_0010, 0x104), None);
    assert_eq!(LinkInfo::parse(u32::MAX, u32::MAX), None);
    assert_eq!(LinkInfo::parse(header, u32::MAX), None);
}
