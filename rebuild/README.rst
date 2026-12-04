rebuild：带指针短二进制记录的重建入口
======================================

只使用验收台已给的材料：签字字段、可选目标偏移、固定位置原字节、
明确允许的填充。材料未给足的字段一律待核，绝不从原始卷暗取缺字。

模块
----

- ``model.py``：不可变数据模型（``SignedField`` / ``PointerTarget`` /
  ``PointerField`` / ``FillGrant`` / ``Placement`` / ``Attempt`` / ``Plan``）。
- ``planner.py``：物理布局规划器 ``plan_layout`` 与写字节入口 ``materialize``。
- ``facade.py``：``rebuild_record``，串起 Construct 的 parse / build / Checksum。
- ``evidence.py``：``evidence_report``，逐字节属主、取材理由、批准区间尝试、
  回滚与无解证据。
- ``scenarios.py``：验收场景与普通 Construct ``Struct``（含 Pointer、
  依赖头部 mode 的 Switch、给定 Checksum）。

规划规则
--------

1. 已签固定位置字段先落位，原偏移不可移动（如 R 保留在 16）。
2. 头内顺读字段（批号、mode、指针槽位）保留原物理位置。
3. 可重定位目标节点按给定顺序处理；节点内按批准目标区间顺序尝试，
   后序节点无解时回滚前序选择，再试下一批准区间。
4. 区间重叠时逐字节比对实际编码：全部相同才允许共用；任一字节不同
   即判定冲突，改用下一批准区间。同数字但大小端不同的来源，先核实际
   编码字节再决定能否共享。
5. 同一节点被多个条目引用时（``reuse_key``）复用同一物理区间，
   不独立 build、不顺序覆盖。
6. 未用区间只能由明确许可的填充覆盖，且跳过已有属主的字节。
7. 全部物理字节属主确定后，才计算校验和；``Checksum`` 在 Construct
   parse 入口完成最终校验。

验收场景（``tests/test_rebuild.py``）
-------------------------------------

- PQR 主样本：P 写 12、Q 写 8、R 留 16；P 的首个批准位置 8 会饿死 Q，
  规划器回滚后改取 12，证据中保留完整尝试链。
- P 限定只能指 8：Q 的两个批准位置分别撞 P 与 R，给出无解证据。
- 一字节部分重叠：同数 0x1122 的 ub/ul 两个节点只在偏移 9 字节相同，
  允许共用该字节；另有不同字节反例，强制让到下一区间。
- 多指针多引用：N1 同时被 p、s 引用，复用单一物理落点。
- 待核材料：缺签字编码的字段抛 ``PendingFieldError``，不接触原卷。
- Switch：mode=2 时走 ``Int16ul`` 分支，成品仍通过 parse/build/Checksum。

运行
----

::

    .venv/bin/python -m pytest tests/test_rebuild.py -v
    .venv/bin/python rebuild_demo.py
