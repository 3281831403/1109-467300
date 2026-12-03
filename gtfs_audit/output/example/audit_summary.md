# GTFS 空白时刻核对报告

- GTFS 来源：`gtfs_audit/example/gtfs/stop_times.txt`
- 行数/车次/规则：4 行 stop_times，2 个车次，2 条行驶停留规则，1 条交班规则
- 可解核心一致：是

## 每处未知时刻的可行范围（最早 ~ 最晚，含端点）

| trip_id | stop_sequence | stop_id | 字段 | 最早 | 最晚 | 最早(秒) | 最晚(秒) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A | 2 | S2 | 到达(arrival_time) | 24:03:00 | 24:04:00 | 86580 | 86640 |
| A | 2 | S2 | 离站(departure_time) | 24:07:00 | 24:08:00 | 86820 | 86880 |

## 冲突

### 冲突 1：交班冲突：A 结束到 B 发车的间隔不足

交班规则 H-AB（handover_rules.csv L2）要求至少 240 秒；按各空白的可行范围，最大可实现间隔为 180 秒（已登记端点的实际间隔为 180 秒），仍差 60 秒。两端时刻均为已登记硬约束，补填空白无法消除该冲突。

- 规则原行：`gtfs_audit/example/handover_rules.csv:2`（H-AB）
  - 原始内容：`{'handover_id': 'H-AB', 'prev_trip_id': 'A', 'next_trip_id': 'B', 'min_handover_seconds': '240', 'max_handover_seconds': '', 'note': 'A ends at Handoff and hands over immediately to B'}`
- GTFS 原行：`gtfs_audit/example/gtfs/stop_times.txt:4` trip=`A` stop_sequence=`3` stop=`HANDOFF` 字段=`arrival_time` 登记值=`24:13:00`
  - 原始行：`{'trip_id': 'A', 'arrival_time': '24:13:00', 'departure_time': '24:13:00', 'stop_id': 'HANDOFF', 'stop_sequence': '3', 'stop_headsign': 'Handoff', 'pickup_type': '0', 'drop_off_type': '0'}`
- GTFS 原行：`gtfs_audit/example/gtfs/stop_times.txt:5` trip=`B` stop_sequence=`1` stop=`HANDOFF` 字段=`departure_time` 登记值=`24:16:00`
  - 原始行：`{'trip_id': 'B', 'arrival_time': '24:16:00', 'departure_time': '24:16:00', 'stop_id': 'HANDOFF', 'stop_sequence': '1', 'stop_headsign': 'Outbound', 'pickup_type': '0', 'drop_off_type': '0'}`
