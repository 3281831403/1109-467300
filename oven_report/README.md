# oven_report

超温面积（度·分钟）报表，建在仓内 `quantities` 包之上的下游模块；`quantities`
本身的普通线性单位转换算法未做任何改动。

## 数据模型

- **绝对炉温记录仪**：`RegisterDevice(id, ABSOLUTE)` + `RegisterSample`，样本值即绝对温度。
- **相对炉温记录仪**：`RegisterDevice(id, RELATIVE)` + `SetZero(ZeroEpoch(...))`
  给出每个采集代次的零点（按绝对温标读），样本值是相对当次零点的增量
  （温差，不挪零点；例如 °F 偏差经纯线性换算后叠加到 °C 零点上）。
- 每个代次（首个之后）的起点即一次**校零切换**。切换时刻落在两个样本之间时，
  左样本依旧登记、右样本依新登记。

## 积分规则

- 采集方承诺两点之间为直线温度变化，只对这种区间积分 `max(T - 设定点, 0)·dt`；
  中途越线时按直线求交点，只积实际超过的三角形部分。
- 切换两侧若没有连接前后基准的边界值，**不**把不相容的两端连成斜坡：
  对应区间记为 `gap`（`missing-left-boundary` / `missing-right-boundary`），
  计入 `unknown_seconds`，面积为零。
- 站点补来切换两侧的确认值（`ConfirmBoundary`）后，两个区间分别补计，
  切换点允许温度跳变。
- 样本覆盖范围之外一律 `no-samples`，不做任何外推。

## 版本与更正

`Batch.apply(event)` 追加更正事件（补边界值、`Retract` 撤回观测等），生成新的
不可变版本；`sign()` 标记已签版本。所有已发布版本均可按任意时间子窗重查：

```python
report = batch.query(t0, t1, setpoint, report_unit="degC*min", version=v)
diff = batch.diff(v_old, v_new, t0, t1, setpoint)
```

- 报表按选定的「温差 × 时间」单位（如 `degC*min`、`degF*h`）给出每个有效区间
  与合计，并附覆盖秒数 / 缺据秒数。
- `diff` 给出更正前后各窗的超温面积、覆盖秒数与差量，并把变化归因到
  依赖变更输入的区段（`affected_inputs` / `changed_segments`）；
  不依赖变更输入的区段与其他设备保持逐位一致（`unchanged_ok`）。
- 每个区段的 `inputs` 列出所依据的原始观测 id，可按原采样重查
  （`batch.observation(sample_id)`）。

## 测试

```bash
python3 -m pytest oven_report/tests -q
```
