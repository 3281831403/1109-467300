# analysis/

液位仪首次越线（first-passage）三方法对比研究。方法与结论见 `REPORT.md`，
所有数字由本目录脚本从 JSON 记录确定性复算。

## 文件

- `record_main.json`：主记录——线性高斯模型参数、8 个采样时点、两探头报文
  （含反向截断、单探头、无数据、换量程后两个接近回包）、可追溯真值种子。
- `record_control.json`：噪声再分配导致首次越线风险翻转的对照记录。
- `engine.py`：联合高斯构建、截断约束、高斯条件化、GHK 重要性抽样、首次越线统计。
- `kalman_compare.py`：pykalman 驱动（masked / stuffed）与手写部分通道 KF/RTS。
- `verify.py`：机器精度一致性与 GHK–scipy 精确矩形概率校验（纯断言，无测试框架）。
- `explore.py`：用固定 RNG 种子从同一模型生成并落盘主记录。
- `run_study.py`：统一入口，产出 `results.json` 并打印全部统计表。
- `results.json`：机器可读结果（每个 PMF 分量带 MCSE，截断似然带 scipy 精确锚点）。

## 复算

```bash
../.venv/bin/python verify.py
../.venv/bin/python run_study.py
```

环境：Python 3.12、numpy 2.5.5、scipy 1.18.1、pykalman 0.11.2；固定 GHK 种子
`20261206`、每估计 800,000 次抽样、对偶均匀变量。
