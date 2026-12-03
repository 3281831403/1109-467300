# axisview_check

只从 NPY 旧字节创建“新轴视图”的布局合法性核对工具。它借用
`npy-append-array` 的增长轴契约（C 序沿轴 0 追加、Fortran 序沿末轴追加、
非增长轴形状必须逐批一致），对候选轴置换 + C/F 标记做跨批次地址核对，
不重排、不修改原数据。

## 命令行

在仓库根目录执行：

```bash
# 读真实 NPY 头（只解析头块，不读 payload）
.venv/bin/python -m axisview_check.cli header evidence/tsc_main/device_tsc.npy
.venv/bin/python -m axisview_check.cli header x.npy --json

# 按清单验证批次坐标与全部候选视图；--out 落完整 JSON；--markdown 出报告
.venv/bin/python -m axisview_check.cli verify scenarios/manifest_tsc_main.json \
    --out evidence/results/manifest_tsc_main.result.json
.venv/bin/python -m axisview_check.cli verify scenarios/manifest_dual_illegal.json \
    --markdown

# 只输出全置换 × C/F 判定矩阵
.venv/bin/python -m axisview_check.cli matrix scenarios/manifest_control_s1.json
```

`verify` 在清单内所有 `expect`/集合预期与批次契约判定都成立时退出码为 0，
否则为 1（候选被正确拒收不算失败，因为清单用 `expect: "fail"` 声明了预期）。

## API

```python
from axisview_check import read_npy_header, run_manifest

header = read_npy_header("evidence/tsc_main/device_tsc.npy")
print(header.shape, header.fortran_order, header.dtype, header.data_offset)

result = run_manifest("scenarios/manifest_tsc_main.json")
for view in result.views:
    print(view.view_id, view.passed, view.first_conflict)
```

`run_manifest` 也接受已解析的 dict 与 `manifest_path=` / `base_dir=`。
返回的 `ManifestResult.to_dict()` 是完整 JSON 可序列化结果。

## 判定规则

对每个候选视图 `(axis_order, fortran_order)`，在每个累计 shape 阶段：

1. **地址恒等**：视图头按其置换与 order 计算的元素索引必须等于规范 C 档
   坐标索引；小样本对第一个时刻的全部原格做穷举扫描并给出首个冲突坐标与
   两个物理地址；大样本用“活动轴步长权重相等”做精确符号判定（不分配数据）。
2. **同一增长轴**：视图在该 order 下的原生追加轴（C→位置 0，F→末位置）
   必须映射到规范增长轴 `time`（规范 C 档为轴 0），且该轴步长等于一个
   尾部 slab 的元素数 `prod(非增长维)`。
3. **dtype 不变**：视图 dtype 必须与原头一致。
4. **批次契约**：每批 shape 只能在规范增长轴上变化，否则与
   `NpyAppendArray.append` 一样判为违规，并给出强制改头会造成的地址碰撞
   见证。
5. **双视图集合**：集合内每个视图都必须通过，且各自要求的增长轴必须一致；
   “首片（某轴长度为 1）碰巧可读”的候选若在第二批次错位或要求不同增长
   次序，集合整体拒收。

## 清单 schema（简）

```json
{
  "schema": "axisview-check/manifest-v1",
  "base_dir": "..",
  "canonical": {"path": "evidence/.../x.npy",
                "axis_names": ["time", "station", "component"],
                "fortran_order": false, "dtype": "int64",
                "initial_shape": [1000000000000000000, 2, 3]},
  "moments": [{"id": "m1", "shape": [1, 2, 3], "values": [1, 2, 3, 4, 5, 6],
               "append": true}],
  "future_batches": [{"id": "f1", "shape": [1, 2, 3]}],
  "views": [{"id": "A", "axis_order": ["component", "station", "time"],
             "fortran_order": true, "expect": "pass"}],
  "include_matrix": true,
  "view_sets": [{"id": "pair", "members": ["V0", "A"], "expect": "compatible"}]
}
```

`axis_order` 元素可以是规范轴索引或 `axis_names` 中的名字。
