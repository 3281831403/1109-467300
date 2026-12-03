# rows

[![Join the chat at https://gitter.im/turicas/rows](https://badges.gitter.im/Join%20Chat.svg)](https://gitter.im/turicas/rows?utm_source=badge&utm_medium=badge&utm_campaign=pr-badge&utm_content=badge)
[![Current version at PyPI](https://img.shields.io/pypi/v/rows.svg)](https://pypi.python.org/pypi/rows)
[![Downloads per month on PyPI](https://img.shields.io/pypi/dm/rows.svg)](https://pypi.python.org/pypi/rows)
![Supported Python Versions](https://img.shields.io/pypi/pyversions/rows.svg)
![Software status](https://img.shields.io/pypi/status/rows.svg)
[![License: LGPLv3](https://img.shields.io/pypi/l/rows.svg)](https://github.com/turicas/rows/blob/develop/LICENSE)

No matter in which format your tabular data is: `rows` will import it,
automatically detect types and give you high-level Python objects so you can
start **working with the data** instead of **trying to parse it**. It is also
locale-and-unicode aware. :)

Want to learn more? [Read the documentation](http://turicas.info/rows) (or
build and browse the docs locally by running `make docs-serve` after installing
`requirements-development.txt`).

## Installation

The easiest way to getting the hands dirty is install rows, using 
pip.

### [PyPI][pypi-rows]

```bash
pip install rows
```

For another ways to instal refer to the Installation section [documentation][install-docs].


## Contribution start guide

The preferred way to start contributing for the project is creating a virtualenv (you can do by using virtualenv,
virtualenvwrapper, pyenv or whatever tool you'd like).

Create the virtualenv:

```bash
mkvirtualenv rows
```

Install all plugins' dependencies:

```bash
pip install --editable .[all]
```

Install development dependencies:

```bash
pip install -r requirements-development.txt
```

## GSB1109 质检宽表口径（版本分列 / 草稿 / 撤回 / 复原）

本仓库在 `rows` 之上新增了质检长期表转宽的**新口径**模块 `rows/qc_pivot.py`
（不改变 `rows.operations.transpose` 的既有行为）：同名项目按定义版本拆成独立的
数值/单位列（如 `磨耗[mm·v1]` 与 `磨耗[%·v2]`），区分不适用/适用未发/明确发空/
有值，支持不可变发布稿与更正稿、按发生号撤回、晚到补单按原发生时间定现行值、
按保存规则复原纵表与核损，以及仅覆盖受影响宽格的月报增量包。

- 方案与需求追溯：[`docs/gsb-qc-pivot.md`](docs/gsb-qc-pivot.md)
- 保存规则：[`rules/gsb_pivot_rules.json`](rules/gsb_pivot_rules.json)
- 场景来源材料：[`data/gsb_qc/`](data/gsb_qc/)
- 一键生成交付包与自检：`.venv/bin/python scripts/gsb_qc_scenario.py build`
  （产物在 `deliverables/gsb-qc/`，自检 `verification_report.json` 全过）
- 场景测试：`.venv/bin/python -m pytest tests/tests_qc_pivot.py -q`

[pypi-rows]: https://pypi.org/project/rows/
[install-docs]: https://turicas.info/rows/installation