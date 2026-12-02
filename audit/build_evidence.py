#!/usr/bin/env python3
"""Build the acceptance re-check disk sample and its historical receipts.

The sample is a hand-assembled v3 CFB (512 byte normal sectors, 64 byte mini
sectors).  Nothing here uses the audited compoundfiles library, so the layout
facts recorded in layout.json are independent evidence.

Physical layout
---------------
sector 0      normal FAT
sector 1      directory (4 x 128 byte entries)
sector 2      root container (mini stream backing), mini sectors m1..m3
sector 3..12  BigStream normal chain (10 sectors, 5120 bytes)
sector 13     mini FAT (its own normal sector)
"""

import json
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
EVIDENCE = os.path.join(HERE, 'evidence')

SECTOR_SIZE = 512
MINI_SIZE = 64
HEADER_SIZE = 512
FREE = 0xFFFFFFFF
END_OF_CHAIN = 0xFFFFFFFE
FAT_SECTOR = 0xFFFFFFFD
DIR_STREAM = 2
DIR_ROOT = 5
NO_STREAM = 0xFFFFFFFF

BIG_NAME = 'BigStream'
SMALL_NAME = 'SmallStream'
BIG_START = 3
BIG_CHAIN_LEN = 10                 # sectors 3..12
BIG_DIR_SIZE = 5000                # overstated directory length, in-bounds
BIG_BODY_LEN = 4450               # delivery body length (receipt B)
BIG_LEGACY_LEN = 4608             # 9 * 512, legacy reader cut (receipt A)
BIG_TAIL = b'\x5a\xa3\x1c\x7e'    # receipt B tail marker (4 bytes)

SMALL_START = 1                    # mini sector id inside root container
SMALL_CHAIN_LEN = 3                # mini sectors m1..m3, 192 bytes
SMALL_DIR_SIZE = 512              # overstated, but below the 4096 mini cutoff
SMALL_BODY_LEN = 100
SMALL_TAIL = b'\x3d\x8b\x07\xc4'

FAT_SECTOR_ID = 0
DIR_SECTOR_ID = 1
ROOT_SECTOR_ID = 2
MINIFAT_SECTOR_ID = 13
TOTAL_SECTORS = 14


def build_fat():
    fat = [FREE] * (SECTOR_SIZE // 4)
    fat[FAT_SECTOR_ID] = FAT_SECTOR
    fat[DIR_SECTOR_ID] = END_OF_CHAIN
    fat[ROOT_SECTOR_ID] = END_OF_CHAIN
    fat[MINIFAT_SECTOR_ID] = END_OF_CHAIN
    for sid in range(BIG_START, BIG_START + BIG_CHAIN_LEN):
        fat[sid] = sid + 1 if sid < BIG_START + BIG_CHAIN_LEN - 1 else END_OF_CHAIN
    return fat


def build_minifat():
    # The mini FAT occupies a whole normal sector: 128 entries in 512 bytes;
    # only the first 16 correspond to mini sectors inside the 512 byte root
    # container, the rest are FREE padding.
    mfat = [FREE] * (SECTOR_SIZE // 4)
    for sid in range(SMALL_START, SMALL_START + SMALL_CHAIN_LEN):
        mfat[sid] = sid + 1 if sid < SMALL_START + SMALL_CHAIN_LEN - 1 else END_OF_CHAIN
    return mfat


def dir_entry(name, entry_type, start, size, left=NO_STREAM, right=NO_STREAM,
              child=NO_STREAM):
    name_bytes = name.encode('utf-16le')
    name_len = (len(name) + 1) * 2
    entry = struct.pack(
        '<64sHBBLLL16sLQQLLL',
        name_bytes,
        name_len,
        entry_type,
        1,                       # black node
        left,
        right,
        child,
        b'\x00' * 16,            # CLSID
        0,                       # user flags
        0,                       # created
        0,                       # modified
        start,
        size & 0xFFFFFFFF,
        (size >> 32) & 0xFFFFFFFF,
    )
    assert len(entry) == 128
    return entry


def build_directory():
    root = dir_entry('Root Entry', DIR_ROOT, ROOT_SECTOR_ID, SECTOR_SIZE,
                     child=1)
    big = dir_entry(BIG_NAME, DIR_STREAM, BIG_START, BIG_DIR_SIZE, right=2)
    small = dir_entry(SMALL_NAME, DIR_STREAM, SMALL_START, SMALL_DIR_SIZE)
    unused = struct.pack(
        '<64sHBBLLL16sLQQLLL',
        b'', 0, 0, 0,
        NO_STREAM, NO_STREAM, NO_STREAM,
        b'\x00' * 16, 0, 0, 0, 0, 0, 0)
    sector = root + big + small + unused
    assert len(sector) == SECTOR_SIZE
    return sector


def build_big_data():
    """10 sectors of chain space; 4450 body bytes then slack."""
    capacity = BIG_CHAIN_LEN * SECTOR_SIZE
    pattern = bytes((i * 37 + 11) & 0xFF for i in range(64))
    data = bytearray((pattern * (capacity // 64 + 1))[:capacity])
    assert BIG_TAIL not in bytes(data[:BIG_BODY_LEN - 4]), \
        'base pattern must not itself contain the tail marker'
    # Authentic body tail: logical offsets 4446..4449, end position 4450.
    data[BIG_BODY_LEN - 4:BIG_BODY_LEN] = BIG_TAIL
    # Slack fill from end-of-body to end of chain.
    for off in range(BIG_BODY_LEN, capacity):
        data[off] = 0x11
    # Marker ending exactly at the legacy cut 4608 (offsets 4604..4607):
    # proves the tail is non-unique inside legacy-readable space. A tail-only
    # search therefore yields two candidate ends: 4450 and 4608.
    data[BIG_LEGACY_LEN - 4:BIG_LEGACY_LEN] = BIG_TAIL
    return bytes(data)


def build_small_data():
    capacity = SMALL_CHAIN_LEN * MINI_SIZE
    data = bytearray(b'\x22' * capacity)
    pattern = bytes((i * 53 + 7) & 0xFF for i in range(SMALL_BODY_LEN - 4))
    data[:SMALL_BODY_LEN - 4] = pattern
    data[SMALL_BODY_LEN - 4:SMALL_BODY_LEN] = SMALL_TAIL
    # Non-unique marker inside the mini slack.
    data[150:154] = SMALL_TAIL
    return bytes(data)


def build_header():
    difat = [FREE] * 109
    difat[0] = FAT_SECTOR_ID
    header = struct.pack(
        '<8s16sHHHHH6sLLLLLLLLL',
        b'\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1',
        b'\x00' * 16,
        0x003E,                  # major version
        0x0003,                  # DLL version (v3: 512 byte sectors)
        0xFFFE,                  # byte order mark
        9,                       # 2**9 = 512 normal sectors
        6,                       # 2**6 = 64 mini sectors
        b'\x00' * 6,
        0,                       # dir sector count (must be 0 in v3)
        1,                       # normal FAT sector count
        DIR_SECTOR_ID,
        0,                       # transaction signature
        4096,                    # mini stream cutoff
        MINIFAT_SECTOR_ID,
        1,                       # mini FAT sector count
        END_OF_CHAIN,            # no master FAT extension
        0,
    )
    header += struct.pack('<109L', *difat)
    header += b'\x00' * (HEADER_SIZE - len(header))
    assert len(header) == HEADER_SIZE
    return header


def logical_to_physical(chain, logical_offset, sector_size, header_size):
    index = logical_offset // sector_size
    inside = logical_offset % sector_size
    return {
        'logical_offset': logical_offset,
        'chain_index': index,
        'sector_id': chain[index],
        'sector_offset': inside,
        'file_offset': header_size + chain[index] * sector_size + inside,
    }


def main():
    os.makedirs(EVIDENCE, exist_ok=True)
    fat = build_fat()
    mfat = build_minifat()
    big_data = build_big_data()
    small_data = build_small_data()

    big_chain = list(range(BIG_START, BIG_START + BIG_CHAIN_LEN))
    small_chain = list(range(SMALL_START, SMALL_START + SMALL_CHAIN_LEN))

    sectors = [b'\x00' * SECTOR_SIZE for _ in range(TOTAL_SECTORS)]
    sectors[FAT_SECTOR_ID] = struct.pack('<%dL' % len(fat), *fat)
    sectors[DIR_SECTOR_ID] = build_directory()
    root = bytearray(SECTOR_SIZE)
    # The mini chain starts at mini sector SMALL_START, so stream logical
    # offset 0 maps to root-container offset SMALL_START * MINI_SIZE.
    for index, mini_sid in enumerate(small_chain):
        begin = mini_sid * MINI_SIZE
        chunk = small_data[index * MINI_SIZE:(index + 1) * MINI_SIZE]
        root[begin:begin + MINI_SIZE] = chunk
    sectors[ROOT_SECTOR_ID] = bytes(root)
    for index, sid in enumerate(big_chain):
        sectors[sid] = big_data[index * SECTOR_SIZE:(index + 1) * SECTOR_SIZE]
    sectors[MINIFAT_SECTOR_ID] = struct.pack('<%dL' % len(mfat), *mfat)

    image = build_header() + b''.join(sectors)
    cfb_path = os.path.join(EVIDENCE, 'acceptance_sample.cfb')
    with open(cfb_path, 'wb') as handle:
        handle.write(image)

    # Firmware-generation variant: one firmware wrote the *volume* capacity
    # into stream length cells. Patch only the BigStream directory size to the
    # volume capacity (the whole container size here), leaving every sector
    # and chain untouched. The normal reader must reject it as out-of-bounds
    # and fall back to the chain capacity 10 * 512 = 5120.
    firmware = bytearray(image)
    big_entry_index = 1                      # root=0, BigStream=1, Small=2
    big_entry_file_offset = (
        HEADER_SIZE + DIR_SECTOR_ID * SECTOR_SIZE
        + big_entry_index * 128)
    size_low_offset = big_entry_file_offset + 120
    volume_capacity = len(image)
    firmware[size_low_offset:size_low_offset + 4] = struct.pack(
        '<L', volume_capacity)
    firmware_path = os.path.join(EVIDENCE, 'acceptance_sample_firmware.cfb')
    with open(firmware_path, 'wb') as handle:
        handle.write(bytes(firmware))

    layout = {
        'file': os.path.basename(cfb_path),
        'file_size': len(image),
        'normal_sector_size': SECTOR_SIZE,
        'mini_sector_size': MINI_SIZE,
        'header_size': HEADER_SIZE,
        'fat_sector': FAT_SECTOR_ID,
        'directory_sector': DIR_SECTOR_ID,
        'root_container_sector': ROOT_SECTOR_ID,
        'minifat_sector': MINIFAT_SECTOR_ID,
        'streams': {
            BIG_NAME: {
                'kind': 'normal',
                'start_sector': BIG_START,
                'fat_chain': big_chain,
                'chain_capacity': BIG_CHAIN_LEN * SECTOR_SIZE,
                'chain_bounds_min': (BIG_CHAIN_LEN - 1) * SECTOR_SIZE,
                'chain_bounds_max': BIG_CHAIN_LEN * SECTOR_SIZE,
                'directory_size': BIG_DIR_SIZE,
                'authentic_body_length': BIG_BODY_LEN,
                'legacy_reader_length': BIG_LEGACY_LEN,
                'tail_marker_hex': BIG_TAIL.hex(),
                'tail_occurrences': sorted({
                    off for off in range(len(big_data) - 3)
                    if big_data[off:off + 4] == BIG_TAIL
                }),
                'authentic_tail_location': logical_to_physical(
                    big_chain, BIG_BODY_LEN - 4, SECTOR_SIZE, HEADER_SIZE),
            },
            SMALL_NAME: {
                'kind': 'mini',
                'start_mini_sector': SMALL_START,
                'minifat_chain': small_chain,
                'chain_capacity': SMALL_CHAIN_LEN * MINI_SIZE,
                'directory_size': SMALL_DIR_SIZE,
                'authentic_body_length': SMALL_BODY_LEN,
                'tail_marker_hex': SMALL_TAIL.hex(),
                'tail_occurrences': sorted({
                    off for off in range(len(small_data) - 3)
                    if small_data[off:off + 4] == SMALL_TAIL
                }),
            },
        },
    }
    with open(os.path.join(EVIDENCE, 'layout.json'), 'w') as handle:
        json.dump(layout, handle, indent=2, sort_keys=True)

    # Historical receipt A: legacy reader length only.
    receipt_a = {
        'receipt': 'A',
        'stream': BIG_NAME,
        'basis': 'legacy_reader',
        'start_sector': BIG_START,
        'reported_length': BIG_LEGACY_LEN,
        'length_unit': 'byte',
        'allocation_unit': SECTOR_SIZE,
        'note': 'length the old read port returned; no body tail recorded',
    }
    # Historical receipt B: delivered body length + last four body bytes.
    receipt_b = {
        'receipt': 'B',
        'stream': BIG_NAME,
        'basis': 'delivery_manifest',
        'start_sector': BIG_START,
        'body_length': BIG_BODY_LEN,
        'tail_marker_hex': BIG_TAIL.hex(),
        'tail_logical_offset': BIG_BODY_LEN - 4,
        'tail_logical_end': BIG_BODY_LEN,
        'tail_location': logical_to_physical(
            big_chain, BIG_BODY_LEN - 4, SECTOR_SIZE, HEADER_SIZE),
        'note': 'tail marker is known to repeat inside the chain slack',
    }
    with open(os.path.join(EVIDENCE, 'receipt_a.json'), 'w') as handle:
        json.dump(receipt_a, handle, indent=2, sort_keys=True)
    with open(os.path.join(EVIDENCE, 'receipt_b.json'), 'w') as handle:
        json.dump(receipt_b, handle, indent=2, sort_keys=True)

    layout['firmware_variant'] = {
        'file': os.path.basename(firmware_path),
        'patched_stream': BIG_NAME,
        'directory_size_overwritten_with': volume_capacity,
        'meaning': 'volume capacity written into the stream length cell',
        'expected_normal_reader_fallback': BIG_CHAIN_LEN * SECTOR_SIZE,
    }
    layout['streams'][BIG_NAME]['tail_only_candidate_ends'] = [
        off + 4 for off in
        layout['streams'][BIG_NAME]['tail_occurrences']
    ]
    layout['streams'][SMALL_NAME]['tail_only_candidate_ends'] = [
        off + 4 for off in
        layout['streams'][SMALL_NAME]['tail_occurrences']
    ]
    with open(os.path.join(EVIDENCE, 'layout.json'), 'w') as handle:
        json.dump(layout, handle, indent=2, sort_keys=True)

    print('wrote', cfb_path, len(image), 'bytes')
    print('Big tail occurrences at logical offsets:',
          layout['streams'][BIG_NAME]['tail_occurrences'])
    print('Small tail occurrences at logical offsets:',
          layout['streams'][SMALL_NAME]['tail_occurrences'])


if __name__ == '__main__':
    main()
