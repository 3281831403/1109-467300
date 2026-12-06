# inputs/ — real package drop zone

Place the real GSB1109-PERSONAL-62782 workbooks in this directory (or a
subdirectory) so the audit can read them inside the agent workspace:

- 今年的真正工作簿（含真实 SUM 公式、本地/全局命名区、两个『实际』列与编号）
- 后来抄的公式册（手抄公式/手抄结果）
- 去年仅存的值班抄表 / 旧签单（缺值位置、允许范围、编号绑定、更正授权）
- 已签历史月报与两张视图（两个月签收锚点）
- 另一条真正未用的旧列所在表

Then run:

```bash
ruby pressure_audit/bin/audit.rb pressure_audit/inputs
```

and transcribe the signed anchors / legal corrections into
`pressure_audit/inputs/rules.json` (schema: `../examples/rules.demo.json`),
then:

```bash
ruby pressure_audit/bin/resolve.rb pressure_audit/inputs pressure_audit/inputs/rules.json \
  --out pressure_audit/output/resolve-report.json
```

This directory is intentionally empty of task data in the shipped run because
the GSB seatbelt sandbox denied the agent read access to the question
directory outside the workspace.
