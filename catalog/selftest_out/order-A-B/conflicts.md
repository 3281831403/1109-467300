# 合并冲突与待报事项

- 硬性冲突（须报交稿人）：2
- 警告：2
- 归并/改号记录：2
- 本地无来源引用：1

## 真实冲突

### [same_device_param_length_mismatch] handover group bad-length declares the same device but clock parameter lengths differ: #clock-cells=<1> at A:/soc/bad-length-a@14, #clock-cells=<2> at B:/soc/bad-length-b@14

```json
{
  "group": "bad-length",
  "kind": "clock",
  "lengths": {
    "1": [
      {
        "board": "A",
        "path": "/soc/bad-length-a@14"
      }
    ],
    "2": [
      {
        "board": "B",
        "path": "/soc/bad-length-b@14"
      }
    ]
  }
}
```

### [pinned_number_collision_both_fixed] signed phandle 13 is claimed by two pinned devices: A:/soc/pinned-hard-a@13 and B:/soc/pinned-hard-b@13; neither side may change

```json
{
  "phandle": 13,
  "owners": [
    {
      "board": "A",
      "path": "/soc/pinned-hard-a@13",
      "eid": "E007",
      "source_phandle": 13,
      "pinned_number": 13
    },
    {
      "board": "B",
      "path": "/soc/pinned-hard-b@13",
      "eid": "E009",
      "source_phandle": 13,
      "pinned_number": 13
    }
  ]
}
```

## 找不到本地来源的引用（实际属性与 cell 位置）

| 板 | 节点路径 | 属性 | 类型 | 引用序号 | phandle cell 下标 | phandle | 说明 |
|---|---|---|---|---|---|---|---|
| A | `/soc/dangling-user` | `clocks` | clock | 0 | 0 | 42 | phandle has no provider source in this board's own tree |

## 警告

- [phandle_collision_movable_side_renumbered] phandle 11 collides between {'board': 'A', 'path': '/soc/pinned-clk@11', 'eid': 'E006', 'final_phandle': 11} and {'board': 'B', 'path': '/soc/other-device@11', 'eid': 'E008', 'final_phandle': None}; the movable side B:/soc/other-device@11 is renumbered
- [phandle_collision_movable_side_renumbered] phandle 7 collides between {'board': 'A', 'path': '/soc/clock-provider@7', 'eid': 'E004', 'final_phandle': 7} and {'board': 'B', 'path': '/soc/reset-provider@7', 'eid': 'E010', 'final_phandle': None}; the movable side B:/soc/reset-provider@7 is renumbered

## 可处理的改号/归并记录

- [phandle_collision_movable_side_renumbered] phandle 14 collides between {'board': 'A', 'path': '/soc/bad-length-a@14', 'eid': 'E002', 'final_phandle': 14} and {'board': 'B', 'path': '/soc/bad-length-b@14', 'eid': 'E003', 'final_phandle': None}; the movable side B:/soc/bad-length-b@14 is renumbered
- [merged_property_conflict] property clock-output-names at output /soc/clk-shared-a@9 differs between sources; keeping clock-output-names from higher-priority source
