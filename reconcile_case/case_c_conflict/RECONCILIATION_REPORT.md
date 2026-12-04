# X12 退件核回报告 · case_c_name_position_conflict

- 案例目录：`reconcile_case/case_c_conflict`
- 批准单制度：`occurrence`
- 分隔符：原发 段 `~` / 元素 `*` / 成分 `:`；重发 段 `~` / 元素 `*` / 成分 `:`
- 身份还原依据：真实物理段序号 + ST 块循环结构 + 批准单签署对应；不使用当前循环路径或段名作为原身份；普通 `x12.parser.parse` 输出保留为基线，未被替换。

## 普通 parse 基线（未替换）

```json
{
  "original": {
    "st_block_count": 1,
    "st_blocks": [
      {
        "segment_ids_in_st_loop": [
          "ST",
          "N1",
          "REF",
          "DTM"
        ],
        "ref_segments_ordinary_parse": [
          "REF*ZZ*C-REF-ORIG~"
        ],
        "parser": "x12.parser.parse 默认 Context 普通解析；该输出原样保留，核对层不替换它"
      }
    ]
  },
  "resend": {
    "st_block_count": 1,
    "st_blocks": [
      {
        "segment_ids_in_st_loop": [
          "ST",
          "N1",
          "REF",
          "DTM",
          "REF"
        ],
        "ref_segments_ordinary_parse": [
          "REF*ZZ*C-REF-ORIG~",
          "REF*ZZ*C-REF-NEXT~"
        ],
        "parser": "x12.parser.parse 默认 Context 普通解析；该输出原样保留，核对层不替换它"
      }
    ]
  }
}
```

## 循环还原佐证（schema parse 路径，不作原身份键）

**原发 original**

| ST 段次 | REF 原字节 | schema 循环路径 |
| --- | --- | --- |
| #3 | `REF*ZZ*C-REF-ORIG` | `ST/1000-PARTY` |

**重发 resend**

| ST 段次 | REF 原字节 | schema 循环路径 |
| --- | --- | --- |
| #3 | `REF*ZZ*C-REF-ORIG` | `ST/1000-PARTY` |
| #5 | `REF*ZZ*C-REF-NEXT` | `ST/1000-PARTY` |

> 循环路径由 `x12.parser` 按案例 schema 重建；重发获准“调循环”，故路径只用于结构佐证，身份认定仍以物理段次 + 批准单签署对应 + 成分证据为准。

## 逐张退件回看

### 退件 `RC-01`（组 `G3-C`，到达序 1）

- 退件声明：段名 `REF`，收件方按其实际收到的 ST 起算的新版段次 **#4**，定位元素 `REF02`，引文 `C-REF-ORIG`
- 真实物理段（新版 #4，全局段序 5）：`DTM*434*20261205`；schema 循环路径：`ST/1000-PARTY`
- **冲突单列**：退件所称段名与真实位置不一致，位置 #4 的真实段是 `DTM`（`DTM*434*20261205`），并非 `REF`；其后下一个同名段在 #5，按规则**不滑动**到该段，本退件不据此自动归属。
- **结论状态**：`conflict`（段名/位置冲突，单列待核）；最终归属：—
- 映射/变更理由链：
  - 【冲突单列】退件称 #4 为 `REF`，但该真实物理段是 `DTM`（字节 `DTM*434*20261205`）；其后下一个同名 `REF` 在 #5，按规则不滑动、不据此映射。

## 整组归属重算

### 组 `G3-C` — 状态 `conflict_only`

- 重算前候选域：`RC-01` → （无候选/冲突）
- 组内退件全部命中段名/位置冲突；冲突已单列，不强制映射

## 冲突清单（单列，不滑动）

- `RC-01`（组 `G3-C`）：退件称 `REF` @ 新版 #4，物理实段为 `DTM`；下一同名段 #5 未被采用。
