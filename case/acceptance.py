# -*- coding: utf-8 -*-
"""验收要求定义（北仓 W3 工单表）。

三条验收要求：
  A1 重复收件检查（目标告警来源）：W3 的收件行 receipt_no 必须唯一，
     重复时产生 Extra 差异 —— 本次要重现的报错签名。
  A2 完整性要求（不可收窄，原样交给验证）：W3 必须具备
     货号(item)、签收联(slip)、签收校验(sigcheck) 三类要件，
     缺一不可（补签联 reslip 可顶签收联）。
  A3 校验码格式检查（已说明可随小样收窄，但本方案不收窄、原样保留）：
     check_code 必须匹配 SG-OK-NNNN；签收联登记行（第 3 行）上的
     无关 Invalid 即由此产生 —— 本次准备遮去的告警。
"""
import csv
import os
import warnings

from datatest import validate, ValidationError
from datatest.requirements import (
    RequiredUnique,
    RequiredSuperset,
    RequiredRegex,
)

warnings.filterwarnings('ignore', message='subset and superset warning')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WORKORDERS_CSV = os.path.join(BASE_DIR, 'workorders.csv')
ATTACHMENT_DIR = os.path.join(BASE_DIR, 'attachments')

TARGET_WAREHOUSE = 'W3'

# A2 完整性要件（不可收窄）。
REQUIRED_INTEGRITY = {'item', 'slip', 'sigcheck'}

# A3 校验码格式。
CHECK_CODE_RE = r'^SG-OK-\d{4}$'

# 报错签名（从全表真实差异对象中选定，见 minimize.py 第 1 步输出）。
TARGET_SIGNATURE = ('Extra', 'RCV-1001')   # A1 重复收件告警
MASKED_SIGNATURE = ('Invalid', 'XX-BAD!!')  # A3 本次准备遮去的告警


def load_rows(path=WORKORDERS_CSV):
    """读取工单表，返回 dict 列表；每行附带 line_bytes（该行原文字节数）。"""
    with open(path, 'rb') as f:
        raw_lines = f.read().splitlines(keepends=True)
    header = raw_lines[0].decode('utf-8')
    rows = []
    reader = csv.DictReader(header.splitlines() + [l.decode('utf-8') for l in raw_lines[1:]])
    for record, raw in zip(reader, raw_lines[1:]):
        record['row'] = int(record['row'])
        record['line_bytes'] = len(raw)
        rows.append(record)
    return rows


def attachment_bytes(row_ids, rows):
    """随件限制：收件行（receipt）必须连同其签收联附件一起带走；
    获准附件可只交一份 —— 同一附件只计一次字节。"""
    names = {r['attachment'] for r in rows
             if r['row'] in row_ids and r['attachment']}
    total = 0
    for name in names:
        with open(os.path.join(ATTACHMENT_DIR, name), 'rb') as f:
            total += len(f.read())
    return total


def sample_bytes(row_ids, rows):
    line_total = sum(r['line_bytes'] for r in rows if r['row'] in row_ids)
    return line_total + attachment_bytes(row_ids, rows)


def receipt_numbers(rows):
    """A1 数据视图：W3 收件行的收件号。"""
    return [r['receipt_no'] for r in rows
            if r['warehouse'] == TARGET_WAREHOUSE
            and r['doc_type'] == 'receipt']


def integrity_tokens(rows):
    """A2 数据视图：W3 已具备的要件。"""
    tokens = set()
    for r in rows:
        if r['warehouse'] != TARGET_WAREHOUSE:
            continue
        if r['item_no']:
            tokens.add('item')
        if r['doc_type'] in ('slip', 'reslip'):  # 补签联可顶签收联
            tokens.add('slip')
        if r['doc_type'] == 'sigcheck':
            tokens.add('sigcheck')
    return tokens


def check_codes(rows):
    """A3 数据视图：W3 各行校验码。"""
    return [r['check_code'] for r in rows
            if r['warehouse'] == TARGET_WAREHOUSE and r['check_code']]


def _collect(requirement_data, requirement):
    """跑一次普通 validate，返回差异列表（通过则为空列表）。"""
    try:
        validate(requirement_data, requirement)
    except ValidationError as err:
        return list(err.differences)
    return []


def run_acceptance(rows):
    """对给定（小样）行集合跑整套验收，返回 {验收号: 差异列表}。"""
    return {
        'A1': _collect(receipt_numbers(rows), RequiredUnique()),
        'A2': _collect(sorted(integrity_tokens(rows)),
                       RequiredSuperset(REQUIRED_INTEGRITY)),
        'A3': _collect(check_codes(rows), RequiredRegex(CHECK_CODE_RE)),
    }


def signatures(differences):
    return {(type(d).__name__,) + tuple(d.args) for d in differences}


def is_feasible(results):
    """小样可行 = A1 恰好重现目标签名，且 A2/A3 无任何差异
    （完整性要求原样通过；被遮去的 Invalid 不出现）。"""
    a1 = results['A1']
    return (len(a1) == 1
            and (type(a1[0]).__name__,) + tuple(a1[0].args) == TARGET_SIGNATURE
            and not results['A2']
            and not results['A3'])
