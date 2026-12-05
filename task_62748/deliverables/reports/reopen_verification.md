# 两家读端真实重开核验报告（GSB1109-PERSONAL-62748）

pydicom `3.1.0.dev0`；全部文件以 `pydicom.dcmread`（非 force）重开，LUT 读端调用 `pydicom.pixels.apply_modality_lut`。

**总体结论：全部通过 ✅**；段 7、帧实例 12、临界码查验 47 笔、读端核验 94 次（线性 + pydicom LUT 各一次）。

密封/哈希：绑定 HMAC=有效，帧固定引用签名=全部有效，附件哈希=一致，DICOM 哈希=一致。

## 每组临界码与参数出处

| 段/帧 | 原码 | 范围 | 线性读端读数 → 参数 | pydicom 读端读数/机制 → 参数 | 码未改 | 核验 |
|---|---:|---|---:|---|:---:|:---:|
| SEG-01/S01-F1 | -4 | primary | 16 → `ATT-A` | 16（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-01/S01-F1 | 0 | primary | 20 → `ATT-A` | 20（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-01/S01-F1 | 6 | primary | 26 → `ATT-A` | 26（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-01/S01-F2 | -8 | primary-boundary-first | 12 → `ATT-A` | 12（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-01/S01-F2 | 2 | primary | 22 → `ATT-A` | 22（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-01/S01-F2 | 15 | primary-boundary-last | 35 → `ATT-A` | 35（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-02/S02-F1 | -3 | primary | 44 → `ATT-B` | 44（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F1 | 0 | primary | 50 → `ATT-B` | 50（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F1 | 5 | primary | 60 → `ATT-B` | 60（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F2 | -6 | primary-boundary-first | 38 → `ATT-B` | 38（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F2 | 2 | primary | 54 → `ATT-B` | 54（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F2 | 11 | primary | 72 → `ATT-B` | 72（modality_lut）→ `ATT-B` | ✓ | ✓ |
| SEG-02/S02-F3 | -2 | primary | 72 → `ATT-C` | 72（modality_lut）→ `ATT-C` | ✓ | ✓ |
| SEG-02/S02-F3 | 1 | primary | 84 → `ATT-C` | 84（modality_lut）→ `ATT-C` | ✓ | ✓ |
| SEG-02/S02-F3 | 6 | primary | 104 → `ATT-C` | 104（modality_lut）→ `ATT-C` | ✓ | ✓ |
| SEG-03/S03-F1 | -4 | old-critical | 96 → `ATT-O` | 96（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-03/S03-F1 | 0 | old-critical | 100 → `ATT-O` | 100（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-03/S03-F1 | 7 | old-critical | 107 → `ATT-O` | 107（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-03/S03-F2 | -8 | old-critical-boundary | 92 → `ATT-O` | 92（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-03/S03-F2 | -1 | old-critical | 99 → `ATT-O` | 99（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-03/S03-F2 | 12 | old-critical | 112 → `ATT-O` | 112（rescale_fallback）→ `ATT-O` | ✓ | ✓ |
| SEG-04/S04-F1 | -2 | primary | 18 → `ATT-A` | 18（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-04/S04-F1 | 1 | primary | 21 → `ATT-A` | 21（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-04/S04-F1 | 10 | primary | 30 → `ATT-A` | 30（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-04/S04-F2 | -7 | primary | 13 → `ATT-A` | 13（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-04/S04-F2 | 3 | primary | 23 → `ATT-A` | 23（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-04/S04-F2 | 14 | primary | 34 → `ATT-A` | 34（modality_lut）→ `ATT-A` | ✓ | ✓ |
| SEG-05/S05-G | -6 | incident-critical | 188 → `ATT-D` | 282（modality_lut）→ `ATT-G` | ✓ | ✓ |
| SEG-05/S05-G | -2 | incident-critical | 196 → `ATT-D` | 294（modality_lut）→ `ATT-G` | ✓ | ✓ |
| SEG-05/S05-G | 0 | incident-critical | 200 → `ATT-D` | 300（modality_lut）→ `ATT-G` | ✓ | ✓ |
| SEG-05/S05-G | 4 | incident-critical | 208 → `ATT-D` | 312（modality_lut）→ `ATT-G` | ✓ | ✓ |
| SEG-06/S06-M1 | 2 | mid-lut-measurement | 410 → `ATT-M1` | 410（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | 5 | mid-lut-measurement | 425 → `ATT-M1` | 425（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | 9 | mid-lut-measurement | 445 → `ATT-M1` | 445（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | 12 | mid-lut-measurement | 460 → `ATT-M1` | 460（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | -4 | shared-negative-supplementary | 380 → `ATT-M1` | 380（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | -3 | shared-negative-supplementary | 385 → `ATT-M1` | 385（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | -2 | shared-negative-supplementary | 390 → `ATT-M1` | 390（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-06/S06-M1 | -1 | shared-negative-supplementary | 395 → `ATT-M1` | 395（modality_lut）→ `ATT-M1` | ✓ | ✓ |
| SEG-07/S07-M2 | 3 | mid-lut-measurement | 371 → `ATT-M2` | 371（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | 6 | mid-lut-measurement | 392 → `ATT-M2` | 392（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | 10 | mid-lut-measurement | 420 → `ATT-M2` | 420（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | 14 | mid-lut-measurement | 448 → `ATT-M2` | 448（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | -4 | shared-negative-supplementary | 322 → `ATT-M2` | 322（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | -3 | shared-negative-supplementary | 329 → `ATT-M2` | 329（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | -2 | shared-negative-supplementary | 336 → `ATT-M2` | 336（modality_lut）→ `ATT-M2` | ✓ | ✓ |
| SEG-07/S07-M2 | -1 | shared-negative-supplementary | 343 → `ATT-M2` | 343（modality_lut）→ `ATT-M2` | ✓ | ✓ |

## 关键分叉的重开证据

- SEG-05/S05-G：线性字段重开为 slope=2/intercept=200，线性读端对码 `[-6,-2,0,4]` 得到 `[188,196,200,208]`，出处指纹匹配 `ATT-D`（旧台相符）；同一文件的 Modality LUT 仍在，pydicom 读端得到 `[282,294,300,312]`，出处匹配 `ATT-G`。
- SEG-03/S03-F1,F2：文件无 ModalityLUTSequence，pydicom 回退 Rescale，两读端均由 `ATT-O`（slope=1/intercept=100）算出旧签读数；序列标签旧签 `GSB62748-OLD-SIGN-7|ref=ATT-O|...` 与绑定钉绑一致。
- SEG-06/S06-M1 与 SEG-07/S07-M2：共用负码 `[-4,-3,-2,-1]` 的重开读数分别为 M1 `[380,385,390,395]` 与 M2 `[322,329,336,343]`，逐码不同，共享附件不成立。

机器可读完整结果：`reports/reopen_verification.json`。
