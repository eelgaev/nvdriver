extern crate std;
use std::{vec, vec::Vec};

use super::*;
use crate::rmapi::server::control_info;

fn layout(plan: Plan) -> &'static Layout {
    match plan {
        Plan::Translate(layout) => layout,
        other => panic!("{other:?}"),
    }
}

fn put(bytes: &mut [u8], offset: usize, value: u32) {
    bytes[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
}

fn get(bytes: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
}

#[test]
fn every_run_stays_inside_both_layouts_and_writes_a_byte_once() {
    for layout in CONTROLS.iter().chain(&ALLOCATIONS).chain(&ESCAPES) {
        let mut old = vec![0u8; layout.old_size as usize];
        let mut new = vec![0u8; layout.new_size as usize];
        each_byte(layout, |from, to| {
            old[from] += 1;
            new[to] += 1;
        });
        assert!(
            old.iter().chain(&new).all(|&count| count <= 1),
            "{:#x}",
            layout.id
        );
        assert!(old.contains(&1), "{:#x} moves nothing", layout.id);
    }
}

#[test]
fn control_sizes_are_the_580_table_sizes() {
    for layout in &CONTROLS {
        assert_eq!(control_info(layout.id).unwrap().param_size, layout.new_size);
        assert!(!REFUSED.contains(&layout.id));
    }
}

#[test]
fn a_block_survives_the_round_trip() {
    for layout in CONTROLS.iter().chain(&ALLOCATIONS).chain(&ESCAPES) {
        let old: Vec<u8> = (0..layout.old_size).map(|i| (i % 251) as u8 + 1).collect();
        let mut new = vec![0xffu8; layout.new_size as usize];
        assert!(encode(layout, &old, &mut new));
        let mut back = old.clone();
        assert!(decode(layout, &new, &mut back));
        assert_eq!(back, old);
        assert!(!encode(layout, &old[1..], &mut new));
        assert!(!decode(layout, &new[1..], &mut back));
    }
}

/// Offsets from the 550.54.15 and 580.178.04 headers, written down by hand.
#[test]
fn known_members_land_at_their_580_offsets() {
    // NVLINK_GET_NVLINK_STATUS: 184-byte links from +8 became 208-byte links from +32.
    let status = layout(control(0x2080_3002, 5896));
    let mut new = vec![0u8; 13_344];
    put(&mut new, 0, 0x3f);
    put(&mut new, 32 + 3 * 208 + 36, 25_781);
    let mut old = vec![0u8; 5896];
    assert!(decode(status, &new, &mut old));
    assert_eq!(get(&old, 0), 0x3f);
    assert_eq!(get(&old, 8 + 3 * 184 + 36), 25_781);
    // GR_GET_INFO_V2: the route behind the list moved from +456 to +472.
    let info = layout(control(0x2080_1228, 472));
    let mut old = vec![0u8; 472];
    put(&mut old, 0, 1);
    put(&mut old, 456, 2);
    let mut new = vec![0xffu8; 488];
    assert!(encode(info, &old, &mut new));
    assert_eq!((get(&new, 0), get(&new, 472)), (1, 2));
    // The two list entries only 580 has are zero.
    assert_eq!(&new[452..468], [0u8; 16]);
    // NVOS46: dmaOffset moved from +40 to +48 and status from +48 to +56.
    let map = escape(0x57, 0x38).unwrap();
    let mut old = vec![0u8; 0x38];
    put(&mut old, 40, 0x1234_5000);
    let mut new = vec![0xffu8; 0x40];
    assert!(encode(map, &old, &mut new));
    assert_eq!(
        (get(&new, 36), get(&new, 40), get(&new, 48)),
        (0, 0, 0x1234_5000)
    );
    put(&mut new, 56, 0x1f);
    assert!(decode(map, &new, &mut old));
    assert_eq!(get(&old, 48), 0x1f);
}

#[test]
fn plans_translate_refuse_or_pass() {
    assert_eq!(control(0x2080_1228, 488), Plan::Refuse, "580 size");
    assert_eq!(control(0x0080_0280, 4), Plan::Same);
    // Display commands that 550 numbers differently from 580.
    assert_eq!(control(0x0073_0120, 12), Plan::Refuse);
    // A privileged control outside the open headers.
    assert_eq!(control(0x2080_e001, 16), Plan::Refuse);
    assert_eq!(layout(allocation(0xc36f)).old_size, 360);
    assert_eq!(layout(allocation(0xc06f)).old_size, 360);
    assert_eq!(layout(allocation(0x90f1)).old_size, 48);
    assert_eq!(layout(allocation(0xfe)).old_size, 8);
    for class in [0xde, 0xa084, 0xc37d, 0xc57e] {
        assert_eq!(allocation(class), Plan::Refuse, "{class:#x}");
    }
    for class in [0x0, 0x41, 0x80, 0x2080, 0xc3c0, 0xc3b5] {
        assert_eq!(allocation(class), Plan::Same, "{class:#x}");
    }
    assert!(escape(0x57, 0x40).is_none());
    assert!(escape(0xd9, 2608).is_none());
    assert!(escape(0xd9, 2600).is_some());
}
