# Datatest 争议包 · 最小披露与独立复现包（`dispute_pack/`）

本目录是针对任务 `reczz28k65fJbR75`（Datatest 争议包）的**供方核对出件与可执行复现包**。
它基于工作区中真实的 `shawnbrown/datatest` 0.12.0.dev1 源码（基线树
`5a4ae6581fa70025a3c6cd4a8d8b0e179f10a7dc`，与真实上游 GPG 签名提交
`bf136eab23c2b6ea36c201e1446fca9243c3fba6` 同一棵树）构建。

## 一句话复跑

```bash
cd /home/zq/feedback/uidreczz28k65fJbR75
bash dispute_pack/run_all.sh
```

该命令执行 `python3 dispute_pack/recheck.py`：独立重测全部体积/行/哈希、重跑目标告警与
正常验收入口、运行四个短案、跑大档 load-once 内存对照、核对真实原签名与原许可、做不可披露
字节扫描，并重新生成 `artifacts/disclosure/` 最小披露三件套。**全部 33 项硬门通过时退出码 0**，
任一不变量失败退出码 1。仅依赖 Python 标准库、仓库内 datatest 源码与系统 pytest（可选，用于入口测试）。

## 任务要求 → 本包落点对照

| 任务书要求 | 落点 | 复跑证据 |
| --- | --- | --- |
| 目标重复告警唯一出现，至少 2 条真实记录 + 1 项共享附件 | `data/records.csv`（REC-DT-0001/2，源行 2/3）、`data/attachments/shared-evidence.txt`（两条记录同一物理文件）；`dp/rules.py` 经真实 `validate.unique` 得到恰好 1 条 `Extra('attachments/shared-evidence.txt')` | `artifacts/evidence.json -> canonical`；`artifacts/rerun/case2_variant_full.log` |
| 上一版删掉校验要求后无法在**正常验收入口**复现；规则不可缩小 | `acceptance/test_dispute_acceptance.py`（`DataTestCase.assertValidUnique` 绿色特征化验收）；`dp/cases.py::case_rule_not_narrowed` 生成 full/deleted/narrowed 三个正常入口变体子进程对照：完整规则 rc=1 且输出目标告警；删除规则与收窄到 `record_id` 均 rc=0/OK | `artifacts/rerun/01_canonical_unittest.log`、`02_dispute_pack_pytest.log`、`case2_variant_{full,deleted,narrowed}.log` |
| 另一次多给了无权限原件；不可披露内容不得进入出件 | `data/policy/revocation.json`（明确撤销配套许可 `REV-DT-2026-0712-01`）；`dp/cases.py::case_license_revoked` 用确定性金丝雀模拟无权限原件（临时目录、用后销毁），`dp/material.scan_files_for_hashes` 对包/出件做 SHA-256 字节扫描 + 阳性对照 | `artifacts/evidence.json -> exclusion_audit`；`artifacts/rerun/` 控制台门 |
| 授权单允许部分附证在多种等价解释中择一，正式要求有明确不可变项 | `data/policy/authorization.json`（`immutable_items` 11 项 + `substitutable_evidence` 3 组）；`dp/disclose.cross_check_authorization` 每次把声明值与实测值逐项核对；路径令牌 ↔ 内容哈希令牌两种等价解释都只产生 1 条告警 | `artifacts/disclosure/disclosure-manifest.json -> immutable_item_checks`；`DISCLOSURE.md` 第 3 节 |
| 从**真实原签名**和**现有验收出件**核对最小披露 | `dp/provenance.py` + `provenance/github-web-flow.gpg`（vendor 公钥）+ `provenance/upstream-bf136eab.commit.raw`：验证上游提交 GitHub web-flow GPG Good Signature（密钥 `4AEE18F83AFDEB23`，签时有效）与三方树 SHA 同一；并重跑 datatest 自带核心验收套件（263 passed/2 skipped） | `artifacts/provenance/signature_verify.log`、`provenance_facts.json`、`artifacts/rerun/00_library_core_tests.log`、`artifacts/baseline/full_pytest.log` |
| 实际文件体积、源行及附件、触发告警与保留约束须**独立复跑** | `dp/material.py`（`stat` 体积、物理行、SHA-256、device/inode）；`recheck.py` 每次重新测量并写入证据 | `artifacts/evidence.json -> material`；`artifacts/rerun/SUMMARY.txt` |
| 无解时可查相冲突的两项原许可 | `dp/licenses.py` 审计基线树中真实许可仪器：项目 Apache-2.0 `LICENSE`；同一兼容文件内 PSF（L9–12）与 MIT（L108–111）两项原始许可；`tests/discover.py` BSD；`requirements.py` Apache 署名；全部锚点与 git 基线 blob 一致，并给出冲突适用结论 | `artifacts/evidence.json -> licenses`；`DISCLOSURE.md` 第 5 节 |
| 短案模拟：同一附件复用 / 规则不可缩小 / 明确撤销配套许可 / 同体积组合 | `dp/cases.py` 四个 case（`case1..case4`），pytest 入口 `acceptance/test_short_cases.py` | `artifacts/evidence.json -> cases`；`artifacts/rerun/02_dispute_pack_pytest.log` |
| 加入无关大档后，真实运行与内存不得为每组候选重复加载完整旧资料 | `dp/perf.py`：16 MiB 确定性无关大档；optimized 一次加载/一次全扫描 + 24 组有界块读取（独立子进程 `getrusage` 峰值 RSS），naive 每组重载对照（24 次全扫）；两模式判定一致 | `artifacts/perf/perf_evidence.json`、`artifacts/rerun/03_perf_optimized.log`、`04_perf_naive.log`；`DISCLOSURE.md` 第 6 节 |

## 目录结构

```
dispute_pack/
├── run_all.sh                         # 一键复跑（仓库根执行）
├── recheck.py                         # 独立复跑主编排（33 项硬门 + 生成出件）
├── README.md
├── __init__.py
├── dp/                                # 实现包（仅标准库 + 仓库内 datatest）
│   ├── paths.py                       # 路径与不可变出处锚点
│   ├── material.py                    # 记录/附件测量、哈希排除扫描
│   ├── rules.py                       # 真实 datatest unique 告警链路
│   ├── cases.py                       # 四个短案 + 正常入口变体对照
│   ├── perf.py                        # load-once vs 每组重载 内存/IO 对照
│   ├── provenance.py                  # GPG 原签名 + 树同一性核对
│   ├── licenses.py                    # 真实原许可声明审计
│   └── disclose.py                    # 最小披露三件套生成 + 授权单核对
├── acceptance/
│   ├── test_dispute_acceptance.py     # 正常验收入口（DataTestCase，绿色特征化）
│   └── test_short_cases.py            # 四短案 pytest 入口
├── data/
│   ├── records.csv                    # 2 条真实记录（源行 2/3）
│   ├── attachments/shared-evidence.txt# 唯一共享附件（797B/16L，两记录共用）
│   └── policy/
│       ├── authorization.json         # 授权单：不可变项 + 可择一附证
│       └── revocation.json           # 配套许可明确撤销文书
└── provenance/
    ├── github-web-flow.gpg            # GitHub web-flow 公钥（验签用）
    └── upstream-bf136eab.commit.raw   # 真实签名提交原始缓冲（离线核对备用）
```

运行产物（不进 git，位于仓库顶层 `artifacts/`）：

- `artifacts/disclosure/DISCLOSURE.md` —— 正式中文最小披露；
- `artifacts/disclosure/disclosure-manifest.json` —— 出件清单哈希 + 不可变项核对；
- `artifacts/disclosure/evidence-facts.json` —— 全量实测事实；
- `artifacts/evidence.json` —— 复跑机器证据总档；
- `artifacts/rerun/` —— 各子进程原始日志与 `SUMMARY.txt`；
- `artifacts/provenance/` —— 验签日志与出处事实；
- `artifacts/perf/` —— 大档与内存对照 JSON；
- `artifacts/baseline/full_pytest.log` —— 任务基线全量测试输出（426 passed/46 skipped/1 环境漂移失败）。

## 单独运行各入口

```bash
# 正常 datatest 验收入口（unittest 风格，datatest.DataTestCase）
python3 -m unittest dispute_pack.acceptance.test_dispute_acceptance -v
# pytest 统一入口（3 个目标告警特征化测试 + 四短案 + perf 冒烟，共 5 项）
python3 -m pytest dispute_pack/acceptance -q
# 内存/IO 对照（输出 JSON）
python3 -m dispute_pack.dp.perf --mode optimized --groups 24 --large-mib 16
python3 -m dispute_pack.dp.perf --mode naive      --groups 24 --large-mib 16
```

## 边界与诚实声明

- 本包**不包含**任何无权限原件或已撤销配套许可原件的字节；短案三的受限原件是运行时在
  `/tmp` 临时目录生成的确定性金丝雀，用后即删，且有哈希扫描与阳性对照证明排除有效。
- 16 MiB 无关大档由 `dp/perf.py` 在 `artifacts/perf/` 确定性生成（不入库、不进出件）。
- 基线全量测试中唯一失败 `tests/test_past_subprocesses.py::test_api07` 是旧 API 兼容子进程
  在 Python 3.12 + 用户态新版 pandas（`pandas.np` 已移除）下的环境漂移，与本争议发现无关；
  datatest 核心验收四模块 263 项全部通过。
- 上游 GPG 密钥 `4AEE18F83AFDEB23` 已于 2024-01-16 过期，但目标签名形成于 2021-12
  （密钥有效期内），`git verify-commit` 输出 `Good signature`；过期提示不改变签名真实性结论。
