# 旧编录机 SGF 注释整理

本次只整理旧编录机留下的 SGF 注释。原文按登记的日文编码（Shift_JIS）
保存；有一版机器**不转义多字节字符的尾字节**，因此注释里两字节字符的
尾字节可能是 `]`（0x5D，如 ゾ = `83 5D`）或 `\`（0x5C，如 ソ =
`83 5C`）。归档机有两种做法（归档单 `allowed_patterns` 给出）：

- `whole-file-unescaped`：整件的注释都按当时日文写法直接写字节；
- `midway-switch`：归档机按字节写到一半才切换到上述做法，前半仍是
  正常转义的 SGF。

## 三处已知的坑（都在 game_a.sgf 中）

1. **尾字节是右方括号**：注释 `形はゾB[手` 中 ゾ 的尾字节是 `]`。按普通
   边界切开，注释在 ゾ 的尾字节处提前结束，后面的 `B[手]` 碰巧仍能读成
   另一个属性（此处恰好是落子属性 B）。
2. **尾字节是反斜杠**：注释 `このソ` 中 ソ 的尾字节是 `\`。朴素读法把它
   当转义符，吞掉后面本用于结束注释的 `]`，使后续节点并入注释。
3. **实际转义的右方括号**：转义区注释 `序盤のゾ形[図3]を参照` 里，
   `[図3]` 的 `]` 是机器正常转义的 `\]`，而 ゾ 被写成 `83 5C 5D`。
   **不能把所有反斜杠（或所有 `\]`）全局换一遍**：那样既会破坏这里的
   真转义，也会把别处的尾字节 `\` 误判成转义。本工具只在词法层面按
   "引导字节配对"区分两种读法，从不做全局替换。

## 方法

`tidy_legacy_comments.py` 对每份归档单：

1. **枚举解释**：切换点 k 的候选取自全部"引导字节后接受影响尾字节"
   的位置（外加 k=0 与 k=文件尾）。k 之前按普通 SGF 词法读，k 起按
   多字节配对读。
2. **筛选**：候选解释必须 (a) 词法、语法合法；(b) 所有值能按登记编码
   解码；(c) 满足归档单中**人工签过的节点关系、落子属性和原属性清单**
   ——签过的关系一字不改，不为把一句话读顺而迁就。
3. **唯一确定** → 转成普通 sgfmill 能直接重读的 UTF-8（根节点
   `CA[UTF-8]`，文本重新按 SGF 转义），并验证：
   - 用未修改的 `sgfmill.sgf.Sgf_game.from_bytes` 重读输出；
   - 逐节点对照树形、落子和注释所附原节点（含两层变例）；
   - 每条迁移注释按其**原字节段**重新烹煮、解码，与输出对照。
4. **两种读法在已签部分相同、在未签注释处分歧** → 整件留档待核。
   不补字；两套解释下的属性和值界都报原字节位置（值内容只照录
   hex，不作解读）。

## 归档单格式（`data/*.sheet.json`）

```json
{
  "file": "game_a.sgf",
  "registered_encoding": "shift_jis",
  "allowed_patterns": ["whole-file-unescaped", "midway-switch"],
  "affected_trail_bytes": ["5c", "5d"],
  "signed": {
    "nodes": [
      {"path": [0, 0], "move": ["W", "dd"], "properties": ["W", "C"]}
    ],
    "relations": [
      {"type": "child_of", "parent": [0], "child": [0, 0]},
      {"type": "child_count", "path": [0, 0, 0, 0], "count": 2}
    ]
  }
}
```

- `path`：从根节点起的子节点下标序列（`[]` 为根）。
- `move`：签过的落子属性（颜色 + 坐标）；`properties`：该节点的原属性
  清单（精确集合）。
- `affected_trail_bytes`：可能受影响的原字节（尾字节范围）。

## 本次处理结果

| 档 | 结论 | 产物 |
| --- | --- | --- |
| `game_a.sgf` | 可唯一确定（midway-switch @ 62） | `out/game_a.utf8.sgf`、`out/game_a.verification.{md,json}` |
| `game_b.sgf` | 留档待核（两种读法已签部分相同、未签注释处分歧） | `out/game_b.review.{md,json}` |

## 复现

```sh
./run_all.sh        # 重新生成数据并跑整理、验证
```

或单跑：

```sh
python3 legacy_comments/make_fixtures.py
python3 legacy_comments/tidy_legacy_comments.py \
    legacy_comments/data/game_a.sheet.json \
    legacy_comments/data/game_b.sheet.json \
    --outdir legacy_comments/out
```

工具通过 `sys.path` 补上仓库根目录后直接 `import sgfmill`；仓库自带的
sgfmill 未做任何改动。
