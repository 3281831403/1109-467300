| 行 | 观测ID | 字段 | 读数 | 结论 | 生效标记 | 来源方式 | 来源位置 | 声明层 | 来源元数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | OBS-001 | pressure | 101.3 | 已确认通过 | true | 读数自身 | $[0].pressure | — | {:checked true :verified-by "calibration-2026-11"} |
| 1 | OBS-001 | temperature | 21.5 | 需复检 | nil | 条目级 | $[0] | — | {:checked nil :site "field" :retracted "container-default"} |
| 1 | OBS-001 | humidity | 45.0 | 需复检 | nil | 条目级 | $[0] | — | {:checked nil :site "field" :retracted "container-default"} |
| 2 | OBS-002 | pressure | 101.3 | 已确认通过 | true | 容器默认 | $ | — | {:checked true :default-source "batch-container" :batch "GSB1109-PERSONAL-59373"} |
| 2 | OBS-002 | temperature | 22.0 | 已确认通过 | true | 容器默认 | $ | — | {:checked true :default-source "batch-container" :batch "GSB1109-PERSONAL-59373"} |
| 2 | OBS-002 | humidity | 46.0 | 已确认通过 | true | 容器默认 | $ | — | {:checked true :default-source "batch-container" :batch "GSB1109-PERSONAL-59373"} |
| 3 | OBS-003 | pressure | 99.9 | 已确认通过 | true | 读数自身 | $[2].pressure | 最近L0（共2层） | {:checked true :layer "nearest"} |
| 3 | OBS-003 | temperature | 23.1 | 已确认通过 | true | 容器默认 | $ | — | {:checked true :default-source "batch-container" :batch "GSB1109-PERSONAL-59373"} |
| 3 | OBS-003 | humidity | 47.5 | 已确认通过 | true | 容器默认 | $ | — | {:checked true :default-source "batch-container" :batch "GSB1109-PERSONAL-59373"} |

