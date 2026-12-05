# GSB1109-PERSONAL-62748 — DICOM 测量复核包（设备仓两段复核）

本目录是题面任务的完整可复现交付：用 pydicom 生成**真实可打开的测量小卷**（12 个 Part-10 DICOM 实例、7 个封存段），建立**核准绑定**（HMAC 签名固定引用 + 内容哈希），用两家读端（线性字段读端 / pydicom Modality LUT 读端）真实重开并逐临界码核验，再用穷举求解给出**最少附件份数**与**不能共同办理清册及边际代价**。

## 一键复现

在仓库根目录（`workspace/`）执行：

```bash
bash task_62748/run_all.sh
# 或分步：
.venv/bin/python task_62748/build_package.py     # 生成全部产物
.venv/bin/python task_62748/solve.py            # 最小附件求解 + 冲突清册
.venv/bin/python task_62748/verify_reopen.py     # 两家真实重开核验（退出码 0=全过）
.venv/bin/python -m pytest task_62748/tests -q  # 15 条验收断言
```

只看某一份 DICOM 的两家读数与参数出处：

```bash
.venv/bin/python task_62748/reviewers.py both task_62748/deliverables/volumes/SEG-05/S05-G.dcm
```

环境：`.venv` 内 pydicom `3.1.0.dev0`（本仓库 `src/` 可编辑安装）+ numpy；仅依赖标准库与 pydicom/numpy，无外部服务。

## 结论速查

- **最少要带 8 份签名定标附件**：`ATT-A, ATT-B, ATT-C, ATT-D, ATT-G, ATT-M1, ATT-M2, ATT-O`。
- 仅按每段**批准候选定标**的反事实最省集为 **7 份**；保住 SEG-05 线性读端的旧临界查验（被改成既有斜率 `ATT-D` 的那组）会 **+1 份 `ATT-D` → 8**。
- SEG-06/SEG-07 共用负码段 `[-4,-3,-2,-1]` 上 `ATT-M1`/`ATT-M2` 读数逐码不同，共用一份附件不可行；相对“两段共用一份”的设想必须拆成 2 份（各 +1 的边际已逐笔标注）。
- SEG-03 仅由序列标签旧签 `OLD-SIGN-7` 钉住 `ATT-O`；按题面禁令不得新建附件令其改读他参，`ATT-O` 为强制成员。
- 核验结果：12 个 DICOM 全部严格重开成功；47 个临界码 × 2 读端 = 94 次核验全部通过；绑定 HMAC、引用签名、附件/DICOM 哈希全部有效；pytest 15 项全过。

完整论证与逐笔清册见 [`ANSWER.md`](ANSWER.md)；机器结果在 `deliverables/reports/`。

## 目录与产物

```
task_62748/
├── ANSWER.md                 # 完整中文答案（计数论证 + 逐笔边际账）
├── README.md                 # 本运行手册
├── gsbcommon.py              #  canonical JSON / SHA-256 / HMAC 密封工具
├── scenario.py               # 题面实例的唯一权威定义（段/帧/码/附件/事件）
├── build_package.py          # 生成 DICOM 小卷 + 附件 + 归档 + 核准绑定
├── reviewers.py              # 两家读端（线性字段 / pydicom apply_modality_lut）+ CLI
├── solve.py                  # 穷举最小集、等价/合并判定、反事实边际、冲突清册
├── verify_reopen.py          # 独立重开核验，写 reports/reopen_verification.*
├── run_all.sh                # 一键 build → solve → verify → pytest
├── tests/test_package.py     # 15 条验收测试（重建并断言全部题面事实）
└── deliverables/
    ├── volumes/SEG-01..SEG-07/*.dcm   # 12 个真实 DICOM 测量小卷（原像素固定）
    ├── attachments/ATT-*.json         # 8 份签名定标附件（线性对 + LUT 描述/条目 + 哈希）
    ├── archive/
    │   ├── code_domains.json          # 每段每帧事后重验码域与临界码像素位置
    │   ├── passed_readings.json       # 每边已通过读数（线性端 / pydicom LUT 端）
    │   ├── candidates.json            # 每段/每帧一份批准候选定标
    │   ├── SEAL.json                  # 归档密封钥（本地可复现模拟）
    │   └── scenario_snapshot.json     # 实例快照
    ├── bindings/approved_binding.json # 核准绑定：固定引用 HMAC、哈希、视源、携带闭包
    └── reports/
        ├── min_attachments.json/.md    # 穷举求解 + 反事实 + 共享/等价核对
        ├── conflict_ledger.json/.csv/.md  # 24 笔对照 / 20 笔非共同办理 + 边际
        └── reopen_verification.json/.md  # 47 码 × 2 端逐笔读数与出处
```

## 数据模型约定

- **附件（Attachment）**：一份带签名的定标参数文档，含线性对 `(RescaleSlope, RescaleIntercept)` 与可选 Modality LUT（`LUTDescriptor=[条目数, 首输入码, 位深]` + 小端 uint16 `LUTData`）；每份有参数哈希并被核准绑定 HMAC 覆盖。
- **段/帧**：每段是一个 DICOM Series（`SeriesInstanceUID`），帧以单帧 DICOM 实例落在 `volumes/SEG-xx/`；SEG-02 的三帧经各自原签固定引用分别取 `ATT-B`/`ATT-C`。
- **临界码位置**：每帧像素为 1 行 `k+2` 列 int16（`PixelRepresentation=1`，负码真实存在），前 `k` 个 flat 像素按序存放临界码，位置记录在 `code_domains.json`。
- **读端语义**：线性端只读 Rescale 字段；pydicom 端直接调用 `pydicom.pixels.apply_modality_lut`（有 LUT 则 LUT 优先并按 `first_map` 裁剪，无 LUT 回退线性）。
- **密封**：绑定与每条固定引用均有 HMAC-SHA256；DICOM 文件与附件均记录 SHA-256；`verify_reopen.py` 全部重算比对。
