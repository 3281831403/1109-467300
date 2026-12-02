# JSON 栈档本机分发口（任务 GSB1109-PERSONAL-59389）

面向 gprof2dot JSON 栈档（`schema.json`）的按签单分发工具与本次交付物都在
`distribution/` 下；工具本体是仓库根目录的
[`gprof2dot_json_distribute.py`](gprof2dot_json_distribute.py)，规格测试在
[`tests/test_json_distribute.py`](tests/test_json_distribute.py)。

- 两份外发样本卷（普通 `gprof2dot -f json` 可直接重读）：
  - `distribution/volumes/alpha.json` — 甲签单（F、R 可见）：R 自耗时 8、真实 `F→R` 直连权重 3、成本 5 走桥接占位（5/5）、成本 2 走叶占位（自耗时 2，F 自耗时 0）、递归同名 R 保留两个不同帧。
  - `distribution/volumes/beta.json` — 乙签单（仅 R 可见，F 键隐去）：R 自耗时仍 8，无 F 键与伪造直连，全隐节点核入成本 2+6=8。
- 图例：`distribution/legend/LEGEND.md` 与 `distribution/legend/direct-and-placeholder.dot`。
- 只给本机档案员的原样本核对：`distribution/archive/original-reconciliation.md`（及同名 `.json`、逐事件 ledger），该目录与 `distribution/source/` 禁止外发。
- 自动核对证据：`distribution/evidence/verification-report.txt`（`RESULT: ALL CHECKS PASSED`）、`distribution/evidence/unittest-report.txt`（15 tests OK）、各 `*.full.dot`。

复现：

```bash
.venv/bin/python gprof2dot_json_distribute.py reconcile --root distribution
.venv/bin/python -m unittest tests.test_json_distribute -v
.venv/bin/python gprof2dot.py -f json -n0 -e0 --show-samples \
    -o distribution/evidence/alpha.full.dot distribution/volumes/alpha.json
```

完整说明、签单格式与占位身份规则见 `distribution/README.md`。
