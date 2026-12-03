# 两套口径 XBRL/iXBRL 分表验收与更正汇总报表

- 任务编号：`GSB1109-PERSONAL-59434`
- 更正编号：`CORR-GSB59434-001`
- 口径版本：首轮 `1.0-original-caliber` → 更正 `2.0-corrected`
- 双格式一致性：通过（普通 XBRL 与 iXBRL 逐事实一致）

## 普通事实 XBRL（XML）

### 首轮验收（handoff 1.0-original-caliber）

| # | 概念 | context | 状态 | 实际分表（采用验收行） | 起作用禁止条件 | 缺失维度 |
|---|------|---------|------|------------------------|----------------|----------|
| 1 | `ex:FirstAccount` | `ctx-shared` | released | `tbl-summary` ← `FA-SUMMARY-PORT`<br>`tbl-appendix` ← `FA-APPENDIX-OLD` | — | — |
| 2 | `ex:SecondAccount` | `ctx-shared` | incomplete | — | — | `port:PortDim` |
| 3 | `ex:FirstAccount` | `ctx-port-explicit` | released | `tbl-summary` ← `FA-SUMMARY-PORT`<br>`tbl-appendix` ← `FA-APPENDIX-OLD` | — | — |
| 4 | `ex:BayProbe` | `ctx-bay` | quarantined | — | `BP-FORBID-ISO-BAY`：t:Bay → `{http://gsb1109.example/2026/isolated-bay}Bay` | — |
| 5 | `t:TextNote` | `ctx-sib-text` | released | `tbl-text-register` ← `TN-PLAIN-TEXT` | — | — |
| 6 | `ex:DecimalAccount` | `ctx-decimal` | released | `tbl-typed-values` ← `DA-DECIMAL` | — | — |
| 7 | `ex:LiteralAccount` | `ctx-literal` | released | `tbl-typed-values` ← `LA-LITERAL` | — | — |

原发生事实 7 条；分表依据 7 条（同一事实多表各留依据，不重复计数）；放行 5，隔离 1，缺维失败 1，禁止命中 1。

### 更正后验收（handoff 2.0-corrected）

| # | 概念 | context | 状态 | 实际分表（采用验收行） | 起作用禁止条件 | 缺失维度 |
|---|------|---------|------|------------------------|----------------|----------|
| 1 | `ex:FirstAccount` | `ctx-shared` | released | `tbl-reconciled` ← `FA-RECONCILED-V2` | — | — |
| 2 | `ex:SecondAccount` | `ctx-shared` | incomplete | — | — | `port:PortDim` |
| 3 | `ex:FirstAccount` | `ctx-port-explicit` | released | `tbl-reconciled` ← `FA-RECONCILED-V2` | — | — |
| 4 | `ex:BayProbe` | `ctx-bay` | quarantined | — | `BP-FORBID-ISO-BAY`：t:Bay → `{http://gsb1109.example/2026/isolated-bay}Bay` | — |
| 5 | `t:TextNote` | `ctx-sib-text` | released | `tbl-text-register` ← `TN-PLAIN-TEXT` | — | — |
| 6 | `ex:DecimalAccount` | `ctx-decimal` | released | `tbl-typed-values` ← `DA-DECIMAL` | — | — |
| 7 | `ex:LiteralAccount` | `ctx-literal` | released | `tbl-typed-values` ← `LA-LITERAL` | — | — |

原发生事实 7 条；分表依据 5 条（同一事实多表各留依据，不重复计数）；放行 5，隔离 1，缺维失败 1，禁止命中 1。

### 更正事件（CORR-GSB59434-001，仅作用于 ex:FirstAccount）

| 顺序 | 事实序 | 概念 | 动作 | 分表 | 旧验收行 | 新验收行 | 原出现 id | 报为期内新增 |
|------|--------|------|------|------|----------|----------|-----------|--------------|
| 1 | 1 | `ex:FirstAccount` | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `gsb59434-xbrl#01#ctx-shared#ex:FirstAccount` | False |
| 2 | 1 | `ex:FirstAccount` | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `gsb59434-xbrl#01#ctx-shared#ex:FirstAccount` | False |
| 3 | 1 | `ex:FirstAccount` | grant | `tbl-reconciled` | `—` | `FA-RECONCILED-V2` | `gsb59434-xbrl#01#ctx-shared#ex:FirstAccount` | False |
| 4 | 3 | `ex:FirstAccount` | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `gsb59434-xbrl#03#ctx-port-explicit#ex:FirstAccount` | False |
| 5 | 3 | `ex:FirstAccount` | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `gsb59434-xbrl#03#ctx-port-explicit#ex:FirstAccount` | False |
| 6 | 3 | `ex:FirstAccount` | grant | `tbl-reconciled` | `—` | `FA-RECONCILED-V2` | `gsb59434-xbrl#03#ctx-port-explicit#ex:FirstAccount` | False |

期内新增原出现：**0**；重发回条：`RCP-R2-XBRL-O01-TBL-SUMMARY-REVOKE-CORR-GSB59434-001`, `RCP-R2-XBRL-O01-TBL-APPENDIX-REVOKE-CORR-GSB59434-001`, `RCP-R2-XBRL-O01-TBL-RECONCILED-GRANT-CORR-GSB59434-001`, `RCP-R2-XBRL-O03-TBL-SUMMARY-REVOKE-CORR-GSB59434-001`, `RCP-R2-XBRL-O03-TBL-APPENDIX-REVOKE-CORR-GSB59434-001`, `RCP-R2-XBRL-O03-TBL-RECONCILED-GRANT-CORR-GSB59434-001`。

## 内联事实 iXBRL（HTML）

### 首轮验收（handoff 1.0-original-caliber）

| # | 概念 | context | 状态 | 实际分表（采用验收行） | 起作用禁止条件 | 缺失维度 |
|---|------|---------|------|------------------------|----------------|----------|
| 1 | `ex:FirstAccount` | `ctx-shared` | released | `tbl-summary` ← `FA-SUMMARY-PORT`<br>`tbl-appendix` ← `FA-APPENDIX-OLD` | — | — |
| 2 | `ex:SecondAccount` | `ctx-shared` | incomplete | — | — | `port:PortDim` |
| 3 | `ex:FirstAccount` | `ctx-port-explicit` | released | `tbl-summary` ← `FA-SUMMARY-PORT`<br>`tbl-appendix` ← `FA-APPENDIX-OLD` | — | — |
| 4 | `ex:BayProbe` | `ctx-bay` | quarantined | — | `BP-FORBID-ISO-BAY`：t:Bay → `{http://gsb1109.example/2026/isolated-bay}Bay` | — |
| 5 | `t:TextNote` | `ctx-sib-text` | released | `tbl-text-register` ← `TN-PLAIN-TEXT` | — | — |
| 6 | `ex:DecimalAccount` | `ctx-decimal` | released | `tbl-typed-values` ← `DA-DECIMAL` | — | — |
| 7 | `ex:LiteralAccount` | `ctx-literal` | released | `tbl-typed-values` ← `LA-LITERAL` | — | — |

原发生事实 7 条；分表依据 7 条（同一事实多表各留依据，不重复计数）；放行 5，隔离 1，缺维失败 1，禁止命中 1。

### 更正后验收（handoff 2.0-corrected）

| # | 概念 | context | 状态 | 实际分表（采用验收行） | 起作用禁止条件 | 缺失维度 |
|---|------|---------|------|------------------------|----------------|----------|
| 1 | `ex:FirstAccount` | `ctx-shared` | released | `tbl-reconciled` ← `FA-RECONCILED-V2` | — | — |
| 2 | `ex:SecondAccount` | `ctx-shared` | incomplete | — | — | `port:PortDim` |
| 3 | `ex:FirstAccount` | `ctx-port-explicit` | released | `tbl-reconciled` ← `FA-RECONCILED-V2` | — | — |
| 4 | `ex:BayProbe` | `ctx-bay` | quarantined | — | `BP-FORBID-ISO-BAY`：t:Bay → `{http://gsb1109.example/2026/isolated-bay}Bay` | — |
| 5 | `t:TextNote` | `ctx-sib-text` | released | `tbl-text-register` ← `TN-PLAIN-TEXT` | — | — |
| 6 | `ex:DecimalAccount` | `ctx-decimal` | released | `tbl-typed-values` ← `DA-DECIMAL` | — | — |
| 7 | `ex:LiteralAccount` | `ctx-literal` | released | `tbl-typed-values` ← `LA-LITERAL` | — | — |

原发生事实 7 条；分表依据 5 条（同一事实多表各留依据，不重复计数）；放行 5，隔离 1，缺维失败 1，禁止命中 1。

### 更正事件（CORR-GSB59434-001，仅作用于 ex:FirstAccount）

| 顺序 | 事实序 | 概念 | 动作 | 分表 | 旧验收行 | 新验收行 | 原出现 id | 报为期内新增 |
|------|--------|------|------|------|----------|----------|-----------|--------------|
| 1 | 1 | `ex:FirstAccount` | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `gsb59434-ixbrl#01#ctx-shared#ex:FirstAccount` | False |
| 2 | 1 | `ex:FirstAccount` | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `gsb59434-ixbrl#01#ctx-shared#ex:FirstAccount` | False |
| 3 | 1 | `ex:FirstAccount` | grant | `tbl-reconciled` | `—` | `FA-RECONCILED-V2` | `gsb59434-ixbrl#01#ctx-shared#ex:FirstAccount` | False |
| 4 | 3 | `ex:FirstAccount` | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `gsb59434-ixbrl#03#ctx-port-explicit#ex:FirstAccount` | False |
| 5 | 3 | `ex:FirstAccount` | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `gsb59434-ixbrl#03#ctx-port-explicit#ex:FirstAccount` | False |
| 6 | 3 | `ex:FirstAccount` | grant | `tbl-reconciled` | `—` | `FA-RECONCILED-V2` | `gsb59434-ixbrl#03#ctx-port-explicit#ex:FirstAccount` | False |

期内新增原出现：**0**；重发回条：`RCP-R2-IXBRL-O01-TBL-SUMMARY-REVOKE-CORR-GSB59434-001`, `RCP-R2-IXBRL-O01-TBL-APPENDIX-REVOKE-CORR-GSB59434-001`, `RCP-R2-IXBRL-O01-TBL-RECONCILED-GRANT-CORR-GSB59434-001`, `RCP-R2-IXBRL-O03-TBL-SUMMARY-REVOKE-CORR-GSB59434-001`, `RCP-R2-IXBRL-O03-TBL-APPENDIX-REVOKE-CORR-GSB59434-001`, `RCP-R2-IXBRL-O03-TBL-RECONCILED-GRANT-CORR-GSB59434-001`。

## 回条（Receipts，追加存储）

| 回条号 | 轮次 | 格式 | 事实序 | 概念 | 类型 | 动作 | 分表 | 验收行 | 关联更正 | 取代 |
|--------|------|------|--------|------|------|------|------|--------|----------|------|
| `RCP-R1-IXBRL-O01-TBL-APPENDIX-RELEASE` | 1 | ixbrl | 1 | `ex:FirstAccount` | release | accept | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `—` |
| `RCP-R1-IXBRL-O01-TBL-SUMMARY-RELEASE` | 1 | ixbrl | 1 | `ex:FirstAccount` | release | accept | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-IXBRL-O02-TBL-SUMMARY-REJECT` | 1 | ixbrl | 2 | `ex:SecondAccount` | rejection | reject | `tbl-summary` | `SA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-IXBRL-O03-TBL-APPENDIX-RELEASE` | 1 | ixbrl | 3 | `ex:FirstAccount` | release | accept | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `—` |
| `RCP-R1-IXBRL-O03-TBL-SUMMARY-RELEASE` | 1 | ixbrl | 3 | `ex:FirstAccount` | release | accept | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-IXBRL-O04-TBL-BAY-REVIEW-QUARANTINE` | 1 | ixbrl | 4 | `ex:BayProbe` | quarantine | quarantine | `tbl-bay-review` | `BP-REVIEW` | `—` | `—` |
| `RCP-R1-IXBRL-O05-TBL-TEXT-REGISTER-RELEASE` | 1 | ixbrl | 5 | `t:TextNote` | release | accept | `tbl-text-register` | `TN-PLAIN-TEXT` | `—` | `—` |
| `RCP-R1-IXBRL-O06-TBL-TYPED-VALUES-RELEASE` | 1 | ixbrl | 6 | `ex:DecimalAccount` | release | accept | `tbl-typed-values` | `DA-DECIMAL` | `—` | `—` |
| `RCP-R1-IXBRL-O07-TBL-TYPED-VALUES-RELEASE` | 1 | ixbrl | 7 | `ex:LiteralAccount` | release | accept | `tbl-typed-values` | `LA-LITERAL` | `—` | `—` |
| `RCP-R1-XBRL-O01-TBL-APPENDIX-RELEASE` | 1 | xbrl | 1 | `ex:FirstAccount` | release | accept | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `—` |
| `RCP-R1-XBRL-O01-TBL-SUMMARY-RELEASE` | 1 | xbrl | 1 | `ex:FirstAccount` | release | accept | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-XBRL-O02-TBL-SUMMARY-REJECT` | 1 | xbrl | 2 | `ex:SecondAccount` | rejection | reject | `tbl-summary` | `SA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-XBRL-O03-TBL-APPENDIX-RELEASE` | 1 | xbrl | 3 | `ex:FirstAccount` | release | accept | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `—` |
| `RCP-R1-XBRL-O03-TBL-SUMMARY-RELEASE` | 1 | xbrl | 3 | `ex:FirstAccount` | release | accept | `tbl-summary` | `FA-SUMMARY-PORT` | `—` | `—` |
| `RCP-R1-XBRL-O04-TBL-BAY-REVIEW-QUARANTINE` | 1 | xbrl | 4 | `ex:BayProbe` | quarantine | quarantine | `tbl-bay-review` | `BP-REVIEW` | `—` | `—` |
| `RCP-R1-XBRL-O05-TBL-TEXT-REGISTER-RELEASE` | 1 | xbrl | 5 | `t:TextNote` | release | accept | `tbl-text-register` | `TN-PLAIN-TEXT` | `—` | `—` |
| `RCP-R1-XBRL-O06-TBL-TYPED-VALUES-RELEASE` | 1 | xbrl | 6 | `ex:DecimalAccount` | release | accept | `tbl-typed-values` | `DA-DECIMAL` | `—` | `—` |
| `RCP-R1-XBRL-O07-TBL-TYPED-VALUES-RELEASE` | 1 | xbrl | 7 | `ex:LiteralAccount` | release | accept | `tbl-typed-values` | `LA-LITERAL` | `—` | `—` |
| `RCP-R2-IXBRL-O01-TBL-APPENDIX-REVOKE-CORR-GSB59434-001` | 2 | ixbrl | 1 | `ex:FirstAccount` | revocation | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `CORR-GSB59434-001` | `RCP-R1-IXBRL-O01-TBL-APPENDIX-RELEASE` |
| `RCP-R2-IXBRL-O01-TBL-RECONCILED-GRANT-CORR-GSB59434-001` | 2 | ixbrl | 1 | `ex:FirstAccount` | grant | grant | `tbl-reconciled` | `FA-RECONCILED-V2` | `CORR-GSB59434-001` | `—` |
| `RCP-R2-IXBRL-O01-TBL-SUMMARY-REVOKE-CORR-GSB59434-001` | 2 | ixbrl | 1 | `ex:FirstAccount` | revocation | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `CORR-GSB59434-001` | `RCP-R1-IXBRL-O01-TBL-SUMMARY-RELEASE` |
| `RCP-R2-IXBRL-O03-TBL-APPENDIX-REVOKE-CORR-GSB59434-001` | 2 | ixbrl | 3 | `ex:FirstAccount` | revocation | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `CORR-GSB59434-001` | `RCP-R1-IXBRL-O03-TBL-APPENDIX-RELEASE` |
| `RCP-R2-IXBRL-O03-TBL-RECONCILED-GRANT-CORR-GSB59434-001` | 2 | ixbrl | 3 | `ex:FirstAccount` | grant | grant | `tbl-reconciled` | `FA-RECONCILED-V2` | `CORR-GSB59434-001` | `—` |
| `RCP-R2-IXBRL-O03-TBL-SUMMARY-REVOKE-CORR-GSB59434-001` | 2 | ixbrl | 3 | `ex:FirstAccount` | revocation | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `CORR-GSB59434-001` | `RCP-R1-IXBRL-O03-TBL-SUMMARY-RELEASE` |
| `RCP-R2-XBRL-O01-TBL-APPENDIX-REVOKE-CORR-GSB59434-001` | 2 | xbrl | 1 | `ex:FirstAccount` | revocation | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `CORR-GSB59434-001` | `RCP-R1-XBRL-O01-TBL-APPENDIX-RELEASE` |
| `RCP-R2-XBRL-O01-TBL-RECONCILED-GRANT-CORR-GSB59434-001` | 2 | xbrl | 1 | `ex:FirstAccount` | grant | grant | `tbl-reconciled` | `FA-RECONCILED-V2` | `CORR-GSB59434-001` | `—` |
| `RCP-R2-XBRL-O01-TBL-SUMMARY-REVOKE-CORR-GSB59434-001` | 2 | xbrl | 1 | `ex:FirstAccount` | revocation | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `CORR-GSB59434-001` | `RCP-R1-XBRL-O01-TBL-SUMMARY-RELEASE` |
| `RCP-R2-XBRL-O03-TBL-APPENDIX-REVOKE-CORR-GSB59434-001` | 2 | xbrl | 3 | `ex:FirstAccount` | revocation | revoke | `tbl-appendix` | `FA-APPENDIX-OLD` | `CORR-GSB59434-001` | `RCP-R1-XBRL-O03-TBL-APPENDIX-RELEASE` |
| `RCP-R2-XBRL-O03-TBL-RECONCILED-GRANT-CORR-GSB59434-001` | 2 | xbrl | 3 | `ex:FirstAccount` | grant | grant | `tbl-reconciled` | `FA-RECONCILED-V2` | `CORR-GSB59434-001` | `—` |
| `RCP-R2-XBRL-O03-TBL-SUMMARY-REVOKE-CORR-GSB59434-001` | 2 | xbrl | 3 | `ex:FirstAccount` | revocation | revoke | `tbl-summary` | `FA-SUMMARY-PORT` | `CORR-GSB59434-001` | `RCP-R1-XBRL-O03-TBL-SUMMARY-RELEASE` |
| `RCV-2025-APPENDIX-ORIGINAL-CALIBER` | 0 | historical | 1 | `ex:FirstAccount` | historical | historical-signoff | `tbl-appendix` | `FA-APPENDIX-OLD` | `—` | `—` |

机器可读完整出件：`acceptance-report.json`；回条台账：`receipt-ledger.json`。
