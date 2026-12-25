extern crate std;

use super::*;
use std::collections::BTreeMap;
use std::{vec, vec::Vec};

const LO: u32 = 0x0010_0e24;
const HI: u32 = 0x0010_0e28;
const GET: u32 = 0x0010_0e2c;
const PUT: u32 = 0x0010_0e30;
const SIZE: u32 = 0x0010_0e34;
const INVALID_STATE: NvStatus = NvStatus(0x40);

#[derive(Default)]
struct Gpu {
    regs: BTreeMap<u32, u32>,
    writes: Vec<(u32, u32)>,
}

impl RegisterIo for Gpu {
    fn read32(&mut self, offset: u32) -> Result<u32, NvStatus> {
        Ok(*self.regs.get(&offset).unwrap_or(&0))
    }
    fn write32(&mut self, offset: u32, value: u32) -> Result<(), NvStatus> {
        self.regs.insert(offset, value);
        self.writes.push((offset, value));
        Ok(())
    }
}

struct Memory(Vec<[u32; 8]>);

impl RingMemory for Memory {
    fn entries(&self) -> u32 {
        self.0.len() as u32
    }
    fn read(&self, slot: u32, word: u32) -> u32 {
        self.0[slot as usize][word as usize]
    }
    fn write(&mut self, slot: u32, word: u32, value: u32) {
        self.0[slot as usize][word as usize] = value;
    }
}

fn packet(tag: u32) -> [u32; 8] {
    [tag << 12, 0, 0, 0, 0, 0, 15, 1 << 31]
}

#[test]
fn enable_programs_queue_0_only_and_disable_turns_it_off() {
    let mut gpu = Gpu::default();
    let ring = Ring::enable(&mut gpu, &Memory(vec![[0; 8]; 512]), 0x12_3456_7000).unwrap();
    assert_eq!(ring.bytes(), 16 * 1024);
    assert_eq!(gpu.regs[&LO], 0x3456_700d);
    assert_eq!(gpu.regs[&HI], 0x12);
    assert_eq!(gpu.regs[&SIZE], 512 | 1 << 29 | 1 << 31);
    assert!(gpu.writes.iter().all(|(reg, _)| (LO..=SIZE).contains(reg)));
    ring.disable(&mut gpu).unwrap();
    assert_eq!(gpu.regs[&SIZE], 0);
}

#[test]
fn enable_skips_a_stale_put_but_not_a_fresh_packet() {
    let mut gpu = Gpu::default();
    gpu.regs.insert(PUT, 3);
    let mut memory = Memory(vec![[0; 8]; 8]);
    assert_eq!(Ring::enable(&mut gpu, &memory, 0x1000).unwrap().get, 3);
    assert_eq!(gpu.regs[&GET] & 0xf_ffff, 3);
    memory.0[0] = packet(1);
    assert_eq!(Ring::enable(&mut gpu, &memory, 0x1000).unwrap().get, 0);
}

#[test]
fn enable_refuses_a_gpu_that_fell_off_the_bus_and_leaves_the_queue_off() {
    let mut gpu = Gpu::default();
    gpu.regs.insert(PUT, u32::MAX);
    assert_eq!(
        Ring::enable(&mut gpu, &Memory(vec![[0; 8]; 8]), 0x1000),
        Err(INVALID_STATE)
    );
    assert_eq!(gpu.regs[&SIZE], 0);
}

#[test]
fn drain_hands_over_in_order_across_the_wrap_and_clears_the_slots() {
    let mut gpu = Gpu::default();
    let mut memory = Memory(vec![[0; 8]; 4]);
    let mut ring = Ring { get: 3, entries: 4 };
    memory.0[3] = packet(1);
    memory.0[0] = packet(2);
    gpu.regs.insert(PUT, 1);
    let mut seen = Vec::new();
    let done = ring.drain(&mut gpu, &mut memory, |p| seen.push(p[0] >> 12));
    assert_eq!(
        done,
        Ok(Drained {
            packets: 2,
            overflow: false
        })
    );
    assert_eq!(seen, [1, 2]);
    assert!(memory.0.iter().all(|slot| *slot == [0; 8]));
    assert_eq!(gpu.writes, [(GET, 1)]);
}

#[test]
fn an_empty_ring_is_left_alone() {
    let mut gpu = Gpu::default();
    let mut ring = Ring { get: 0, entries: 4 };
    let done = ring.drain(&mut gpu, &mut Memory(vec![[0; 8]; 4]), |_| panic!());
    assert_eq!(done, Ok(Drained::default()));
    assert!(gpu.writes.is_empty());
}

#[test]
fn a_full_ring_is_drained_once_and_the_overflow_flag_cleared() {
    let mut gpu = Gpu::default();
    let mut memory = Memory(vec![packet(9); 4]);
    let mut ring = Ring { get: 2, entries: 4 };
    gpu.regs.insert(PUT, 1 | 1 << 31);
    let done = ring.drain(&mut gpu, &mut memory, |_| {}).unwrap();
    assert_eq!(done.packets, 4);
    assert!(done.overflow);
    assert_eq!(gpu.writes, [(GET, 2), (GET, 2 | 1 << 30 | 1 << 31)]);
}

#[test]
fn only_copy_and_host_engines_go_to_uvm() {
    for (engine, expected) in [
        (4, false),
        (14, false),
        (15, true),
        (23, true),
        (24, false),
        (31, false),
        (32, true),
        (45, true),
        (46, false),
        (64, false),
    ] {
        let mut words = packet(1);
        words[6] = engine;
        let decoded = FaultPacket::decode(&words);
        assert_eq!(serviceable_engine(&decoded), expected, "engine {engine}");
    }
}

#[test]
fn only_a_video_memory_instance_names_a_channel() {
    assert_eq!(
        channel_instance(&FaultPacket::decode(&packet(5))),
        Some(0x5000)
    );
    assert_eq!(channel_instance(&FaultPacket::decode(&packet(0))), None);
    let mut sysmem = packet(5);
    sysmem[0] |= 2 << 8;
    assert_eq!(channel_instance(&FaultPacket::decode(&sysmem)), None);
}
