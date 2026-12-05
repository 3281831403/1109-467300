# 合成研究采集稽核底账

## 发布记录链（按 PriorFileOID / 时间回放）

| FileOID | PriorFileOID | 类型 | CreationDateTime | 事务数 |
| --- | --- | --- | --- | --- |
| ODM.AUDIT.F1 |  | Snapshot | 2026-01-10T12:00:00 | 7 |
| ODM.AUDIT.F2 | ODM.AUDIT.F1 | Transactional | 2026-01-12T15:00:00 | 7 |
| ODM.AUDIT.F3 | ODM.AUDIT.F2 | Transactional | 2026-02-01T12:00:00 | 4 |
| ODM.AUDIT.F4 | ODM.AUDIT.F3 | Transactional | 2026-02-03T09:00:00 | 4 |
| ODM.AUDIT.F5 | ODM.AUDIT.F4 | Transactional | 2026-03-01T10:00:00 | 7 |

## 双视角稽核明细（当时能填 / 补更后再打开）

| 访视(重复键) | 层级 | 表/栏 | 条件 | 当时控制值 | 当时判定 | 参照时点(文件) | 当前控制值 | 当前预览 | 表曾存在 | 表现存 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EV.VISIT#1 | Form | FM.FOLLOWUP#1 | CD.FU_HIDDEN_WHEN_NO | IT.PREQUYN='YES' | 可填(displayable) | 2026-01-10T09:10:00 (ODM.AUDIT.F1) | IT.PREQUYN='NO' | 不显示(hidden) | True | True |
| EV.VISIT#1 | Item | FM.FOLLOWUP#1/IT.FUDESC | CD.FU_HIDDEN_WHEN_NO | IT.PREQUYN='YES' | 可填(displayable) | 2026-01-10T09:10:00 (ODM.AUDIT.F1) | IT.PREQUYN='NO' | 不显示(hidden) | True | True |
| EV.VISIT#1 | Form | FM.SCREEN# | 无条件 |  | 可填(displayable) | 2026-01-12T14:05:00 (ODM.AUDIT.F2) |  | 可填(displayable) | True | True |
| EV.VISIT#2 | Form | FM.SCREEN# | 无条件 |  | 可填(displayable) | 2026-02-01T10:10:00 (ODM.AUDIT.F3) |  | 可填(displayable) | True | True |
| EV.VISIT#2 | Form | FM.FOLLOWUP# | CD.FU_HIDDEN_WHEN_NO | IT.PREQUYN=None | 无法证明(unprovable) | 2026-02-01T10:10:00 (ODM.AUDIT.F3) | IT.PREQUYN='YES' | 可填(displayable) | False | False |
| EV.VISIT#3 | Form | FM.FOLLOWUP#1 | CD.FU_HIDDEN_WHEN_NO | IT.PREQUYN='YES' | 可填(displayable) | 2026-03-01T09:06:00 (ODM.AUDIT.F5) | IT.PREQUYN='YES' | 可填(displayable) | True | True |
| EV.VISIT#3 | Item | FM.FOLLOWUP#1/IT.FUDESC | CD.FU_HIDDEN_WHEN_NO | IT.PREQUYN='YES' | 可填(displayable) | 2026-03-01T09:06:00 (ODM.AUDIT.F5) | IT.PREQUYN='YES' | 可填(displayable) | True | True |
| EV.VISIT#3 | Form | FM.SCREEN# | 无条件 |  | 可填(displayable) | 2026-03-01T09:06:00 (ODM.AUDIT.F5) |  | 可填(displayable) | True | True |

## 无法证明是否显示过的表（不允许凭空出现）

### EV.VISIT#2 / FM.FOLLOWUP#

- 条件：CD.FU_HIDDEN_WHEN_NO audit-expression: IT.PREQUYN == 'NO'
- 结论：No FormData node exists in any replayed ODM record for this visit occurrence; the current condition could open the form but the display cannot be proven historically and no form may be materialized.
- 每个已发布状态对本次实际访视的回算：

| FileOID | CreationDateTime | 条件结果 | 判定 |
| --- | --- | --- | --- |
| ODM.AUDIT.F1 | 2026-01-10T12:00:00 | 无法证明 | 无法证明(unprovable) |
| ODM.AUDIT.F2 | 2026-01-12T15:00:00 | 无法证明 | 无法证明(unprovable) |
| ODM.AUDIT.F3 | 2026-02-01T12:00:00 | 无法证明 | 无法证明(unprovable) |
| ODM.AUDIT.F4 | 2026-02-03T09:00:00 | false | 可填(displayable) |
| ODM.AUDIT.F5 | 2026-03-01T10:00:00 | false | 可填(displayable) |

## 异常（无落点的 Update/Context 等）

无。
