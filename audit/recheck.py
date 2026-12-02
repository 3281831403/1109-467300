#!/usr/bin/env python3
"""Re-adjudicate the historical CFB acceptance receipts.

For every original stream the script keeps three evidence classes separate and
records, per stream, *which* class each length comes from:

  DIRECTORY        the size cell in the directory entry (untrusted: one
                   firmware generation wrote the volume capacity there)
  RECEIPT_A        legacy read-port length (what the old reader could read,
                   rounded down to the port's allocation unit)
  RECEIPT_B        delivery body length plus the last four body bytes
  READER_FALLBACK  the length the current compoundfiles reader actually
                   exposes after its in-code bounds clamp
  PLATTER_TAIL     a tail marker physically located in the stream's chain
                   space on the container, mapped logical -> file offset

Rules (mirrors the acceptance policy):
  * A body length + tail that both match the platter stamps a release cut at
    the body length only. Anything the old/current reader can still read past
    it is review material, never part of the stamped body.
  * With only a tail marker and no body length, every in-chain occurrence is a
    possible end; more than one means the end cannot be fixed and the original
    is held for review. The directory is never rewritten to force a result.
  * With no compatible material the original is held for review.
"""

import json
import os
import warnings

import compoundfiles as cf

HERE = os.path.dirname(os.path.abspath(__file__))
EVIDENCE = os.path.join(HERE, 'evidence')

NORMAL_UNIT = 512
MINI_UNIT = 64


def load_json(name):
    with open(os.path.join(EVIDENCE, name)) as handle:
        return json.load(handle)


def observe(path):
    """Open an image and report each reader's effective length + warnings."""
    result = {}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        doc = cf.CompoundFileReader(path)
        for entity in doc.root:
            if not entity.isfile:
                continue
            stream = doc.open(entity)
            kind = type(stream).__name__
            unit = NORMAL_UNIT if kind == 'CompoundFileNormalStream' else MINI_UNIT
            chain = list(stream._sectors)
            payload = stream.read()
            info = {
                'reader_class': kind,
                'allocation_unit': unit,
                'directory_size': entity.size,
                'start_sector': entity._start_sector,
                'chain': chain,
                'reader_effective_length': stream._length,
                'payload': payload,
                'header_size': stream._header_size,
                'sector_size': stream._sector_size,
            }
            if kind == 'CompoundFileMiniStream':
                backing = stream._file
                info['root_container_chain'] = list(backing._sectors)
                info['backing_header_size'] = backing._header_size
                info['backing_sector_size'] = backing._sector_size
                info['mini_sector_size'] = stream._sector_size
            result[entity.name] = info
            stream.close()
        doc.close()
    result['_warnings'] = [
        '%s: %s' % (type(item.message).__name__, item.message)
        for item in caught
    ]
    return result


def find_tail_offsets(payload, marker):
    return [
        offset for offset in range(len(payload) - len(marker) + 1)
        if payload[offset:offset + len(marker)] == marker
    ]


def normal_file_offset(header_size, sector_size, chain, logical_offset):
    index = logical_offset // sector_size
    inside = logical_offset % sector_size
    sector_id = chain[index]
    return {
        'logical_offset': logical_offset,
        'chain_index': index,
        'sector_id': sector_id,
        'sector_offset': inside,
        'file_offset': header_size + sector_id * sector_size + inside,
    }


def mini_file_offset(root_chain, header_size, sector_size, mini_chain,
                     mini_sector_size, logical_offset):
    index = logical_offset // mini_sector_size
    inside = logical_offset % mini_sector_size
    mini_sector_id = mini_chain[index]
    root_logical = mini_sector_id * mini_sector_size + inside
    return {
        'logical_offset': logical_offset,
        'mini_chain_index': index,
        'mini_sector_id': mini_sector_id,
        'root_container_logical_offset': root_logical,
        'backing_normal_sector': root_chain[root_logical // sector_size],
        'file_offset': normal_file_offset(
            header_size, sector_size, root_chain, root_logical)['file_offset'],
    }


def adjudicate_big(obs, receipts, layout_big):
    marker = bytes.fromhex(layout_big['tail_marker_hex'])
    receipt_b = next(r for r in receipts if r['receipt'] == 'B')
    receipt_a = next(r for r in receipts if r['receipt'] == 'A')
    tail_offsets = find_tail_offsets(obs['payload'], marker)
    locations = [
        normal_file_offset(
            obs['header_size'], obs['sector_size'], obs['chain'], offset)
        for offset in tail_offsets
    ]
    candidate_ends = sorted({offset + 4 for offset in tail_offsets})

    body_length = receipt_b['body_length']
    body_tail_offset = body_length - 4
    platter_matches_receipt = (
        body_tail_offset in tail_offsets
        and obs['payload'][body_tail_offset:body_tail_offset + 4] == marker
    )

    release = None
    if platter_matches_receipt:
        release = body_length

    tail_only = [
        {
            'candidate_end': end,
            'basis': 'PLATTER_TAIL',
            'location': locations[i],
        }
        for i, end in enumerate(candidate_ends)
    ]

    return {
        'stream': 'BigStream',
        'kind': 'normal',
        'lengths': {
            'directory_size': {
                'value': obs['directory_size'],
                'basis': 'DIRECTORY',
            },
            'receipt_a_legacy_length': {
                'value': receipt_a['reported_length'],
                'basis': 'RECEIPT_A',
                'allocation_unit': receipt_a['allocation_unit'],
            },
            'receipt_b_body_length': {
                'value': body_length,
                'basis': 'RECEIPT_B',
            },
            'reader_effective_length': {
                'value': obs['reader_effective_length'],
                'basis': 'READER_FALLBACK',
                'allocation_unit': obs['allocation_unit'],
            },
            'chain_capacity': {
                'value': len(obs['chain']) * obs['sector_size'],
                'basis': 'FAT_CHAIN',
            },
        },
        'tail': {
            'marker_hex': marker.hex(),
            'logical_occurrences': tail_offsets,
            'physical_locations': locations,
            'tail_only_candidate_ends': tail_only,
        },
        'receipt_b_platter_match': platter_matches_receipt,
        'verdict': {
            'with_receipt_b': {
                'release_cut': release,
                'release_basis': 'RECEIPT_B + PLATTER_TAIL' if release else None,
                'stamped_range': [0, release] if release else None,
                'review_only_ranges': [
                    [release, receipt_a['reported_length']],
                    [receipt_a['reported_length'], obs['reader_effective_length']],
                ] if release else None,
                'note': 'legacy tail segment is readable for review but is not stamped',
            },
            'tail_only': {
                'candidate_ends': candidate_ends,
                'decision': ('AMBIGUOUS_HOLD' if len(candidate_ends) > 1
                             else 'UNIQUE_END'),
                'note': 'no body length supplied; directory is not rewritten',
            },
        },
    }


def adjudicate_small(obs, layout_small):
    marker = bytes.fromhex(layout_small['tail_marker_hex'])
    tail_offsets = find_tail_offsets(obs['payload'], marker)
    chain_capacity = len(obs['chain']) * obs['sector_size']
    locations = [
        mini_file_offset(
            obs['root_container_chain'],
            obs['backing_header_size'],
            obs['backing_sector_size'],
            obs['chain'],
            obs['mini_sector_size'],
            offset,
        )
        for offset in tail_offsets
    ]
    return {
        'stream': 'SmallStream',
        'kind': 'mini',
        'lengths': {
            'directory_size': {
                'value': obs['directory_size'],
                'basis': 'DIRECTORY',
            },
            'reader_effective_length': {
                'value': obs['reader_effective_length'],
                'basis': 'READER_FALLBACK',
                'allocation_unit': obs['allocation_unit'],
            },
            'chain_capacity': {
                'value': chain_capacity,
                'basis': 'MINIFAT_CHAIN',
            },
        },
        'tail': {
            'marker_hex': marker.hex(),
            'logical_occurrences': tail_offsets,
            'physical_locations': locations,
        },
        'verdict': {
            'decision': 'HOLD_REVIEW',
            'reason': ('directory length is overstated and there is no '
                       'compatible body-length receipt'),
            'directory_rewritten': False,
            'note': ('mini port clamps to its own 64-byte allocation unit; '
                     'a normal port would clamp on 512-byte units'),
        },
    }


def main():
    layout = load_json('layout.json')
    receipt_a = load_json('receipt_a.json')
    receipt_b = load_json('receipt_b.json')
    receipts = [receipt_a, receipt_b]

    base = observe(os.path.join(EVIDENCE, layout['file']))
    firmware = observe(
        os.path.join(EVIDENCE, layout['firmware_variant']['file']))

    report = {
        'sample': layout['file'],
        'firmware_variant': layout['firmware_variant'],
        'base_image_warnings': base['_warnings'],
        'firmware_image_warnings': firmware['_warnings'],
        'reader_port_cross_check': {
            'normal_port_allocation_unit': NORMAL_UNIT,
            'mini_port_allocation_unit': MINI_UNIT,
            'big_normal_fallback_firmware':
                firmware['BigStream']['reader_effective_length'],
            'small_mini_fallback':
                base['SmallStream']['reader_effective_length'],
        },
        'streams': [
            adjudicate_big(base['BigStream'], receipts,
                           layout['streams']['BigStream']),
            adjudicate_small(base['SmallStream'],
                             layout['streams']['SmallStream']),
        ],
    }

    with open(os.path.join(EVIDENCE, 'report.json'), 'w') as handle:
        json.dump(report, handle, indent=2, sort_keys=True)

    print(json.dumps(report, indent=2, sort_keys=True))
    return report


if __name__ == '__main__':
    main()
