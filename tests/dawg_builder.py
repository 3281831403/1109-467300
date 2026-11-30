# -*- coding: utf-8 -*-
"""
Minimal pure-Python builder for the dawgdic double-array format read by
``dawg_python.wrapper``.

The production package is read-only and the C ``dawg`` extension is not
available in this environment, so tests use this helper to materialize a
small DAWG on disk and load it through the real wrapper code.  It builds a
non-minimized double-array trie (plus the companion Guide array) which is
enough to exercise retrieval, completion and payload handling.
"""
from __future__ import absolute_import, unicode_literals

import array
import os
import struct
import tempfile

from dawg_python.units import HAS_LEAF_BIT, IS_LEAF_BIT
import dawg_python


class _TrieNode(object):
    __slots__ = ("children", "terminal", "value")

    def __init__(self):
        self.children = {}
        self.terminal = False
        self.value = 0


def _build_trie(byte_keys):
    root = _TrieNode()
    for key, value in byte_keys:
        node = root
        for label in key:
            next_node = node.children.get(label)
            if next_node is None:
                next_node = _TrieNode()
                node.children[label] = next_node
            node = next_node
        node.terminal = True
        node.value = value
    return root


def _build_double_array(root):
    from collections import deque

    units = [0]
    used = {0}
    node_index = {id(root): 0}
    first_child = {}
    sibling = {}
    queue = deque([root])

    while queue:
        trie_node = queue.popleft()
        index = node_index[id(trie_node)]
        labels = sorted(trie_node.children)

        base = 1
        while True:
            candidate = [index ^ base ^ label for label in labels]
            if trie_node.terminal:
                candidate.append(index ^ base)
            if (len(set(candidate)) == len(candidate)
                    and all(target not in used for target in candidate)):
                break
            base += 1

        assert base < (1 << 21)
        needed = max(candidate) + 1 if candidate else 0
        if needed > len(units):
            units.extend([0] * (needed - len(units)))

        unit = (base << 10) | (units[index] & 0xFF)
        if trie_node.terminal:
            unit |= HAS_LEAF_BIT
        units[index] = unit

        if labels:
            first_child[index] = labels[0]
        for position, label in enumerate(labels):
            child = trie_node.children[label]
            child_index = index ^ base ^ label
            node_index[id(child)] = child_index
            used.add(child_index)
            units[child_index] = label
            if position + 1 < len(labels):
                sibling[child_index] = labels[position + 1]
            queue.append(child)

        if trie_node.terminal:
            leaf_index = index ^ base
            used.add(leaf_index)
            units[leaf_index] = IS_LEAF_BIT | (
                trie_node.value & ~IS_LEAF_BIT & 0xFFFFFFFF)

    # Pad so every (index ^ offset ^ label) probe stays inside the
    # arrays; a zero unit reads as a label mismatch, i.e. no edge.
    from dawg_python import units as unit_helpers
    bound = len(units)
    for index, unit in enumerate(units):
        if unit & IS_LEAF_BIT:
            continue
        base = unit_helpers.offset(unit)
        bound = max(bound, ((index ^ base) | 0xFF) + 1)
    units.extend([0] * (bound - len(units)))

    guide = bytearray(bound * 2)
    for index, label in first_child.items():
        guide[index * 2] = label
    for index, label in sibling.items():
        guide[index * 2 + 1] = label

    return units, guide


def _write(path, units, guide=None):
    with open(path, "wb") as handle:
        handle.write(struct.pack(str("=I"), len(units)))
        array.array(str("I"), units).tofile(handle)
        if guide is not None:
            handle.write(struct.pack(str("=I"), len(units)))
            array.array(str("B"), guide).tofile(handle)


def _load(cls, units, guide=None):
    handle, path = tempfile.mkstemp(suffix=".dawg")
    os.close(handle)
    try:
        _write(path, units, guide)
        return cls().load(path)
    finally:
        os.remove(path)


def make_completion_dawg(words):
    root = _build_trie(
        [(word.encode("utf8"), 0) for word in words])
    units, guide = _build_double_array(root)
    return _load(dawg_python.CompletionDAWG, units, guide)


def make_bytes_dawg(items):
    from binascii import b2a_base64

    byte_keys = []
    for word, payload in items:
        encoded = b2a_base64(payload)[:-1]
        byte_keys.append(
            (word.encode("utf8") + b"\x01" + encoded, 0))
    root = _build_trie(byte_keys)
    units, guide = _build_double_array(root)
    return _load(dawg_python.BytesDAWG, units, guide)
