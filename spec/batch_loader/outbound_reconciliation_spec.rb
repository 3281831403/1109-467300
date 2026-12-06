# frozen_string_literal: true

require_relative "../../lib/batch_loader"

RSpec.describe BatchLoader::OutboundTable do
  Outbound = BatchLoader::Outbound

  let(:registry) { Outbound::Registry.new }

  def receipt(id:, version:, columns:, page: "Q", permission: nil)
    Outbound::Receipt.new(id: id, page: page, version: version, permission: permission, columns: columns)
  end

  def table_a(registry: nil, version: 4, **overrides)
    registry ||= self.registry
    described_class.new(
      name: "甲",
      page: "Q",
      version: version,
      columns: { warehouse: :zone_read },
      registry: registry,
      **overrides
    )
  end

  def table_b(registry: nil, version: 4, **overrides)
    registry ||= self.registry
    described_class.new(
      name: "乙",
      page: "Q",
      version: version,
      columns: { warehouse: :zone_read, route: :route_read },
      registry: registry,
      **overrides
    )
  end

  after do
    BatchLoader::Executor.clear_current
    Outbound::Registry.clear_current
  end

  describe "建表契约" do
    it "固定上级册页与每个栏的取数许可" do
      table = described_class.new(
        page: "Q",
        version: 4,
        columns: { warehouse: :zone_read, route: Outbound::Permission.new(:route_read) }
      )

      expect(table.page.code).to eq("Q")
      expect(table.version).to eq(4)
      expect(table.column_names).to eq(%i[warehouse route])
      expect(table.column_permissions[:warehouse].name).to eq(:zone_read)
      expect(table.column_permissions[:route].name).to eq(:route_read)
    end

    it "只让每张表看到自己准取的栏" do
      a = table_a
      b = table_b

      expect(a.allowed?(:warehouse)).to be(true)
      expect(a.allowed?(:route)).to be(false)
      expect(b.allowed?(:warehouse)).to be(true)
      expect(b.allowed?(:route)).to be(true)
      expect(a.column_names).to eq([:warehouse])
      expect(b.column_names).to eq(%i[warehouse route])

      expect { a.cell(:route) }.to raise_error(BatchLoader::Outbound::PermissionDenied)
      expect { a[:route] }.to raise_error(BatchLoader::Outbound::PermissionDenied)
      expect(b.cell(:route)).to be_a(Outbound::Cell)
    end

    it "支持数组式栏声明并以栏名作为默认许可" do
      table = described_class.new(page: "Q", columns: %i[warehouse route])
      expect(table.column_permissions[:warehouse].name).to eq(:warehouse)
      expect(table.column_permissions[:route].name).to eq(:route)
    end
  end

  describe "收件登记与分批结单" do
    it "甲只查库区：库区明确空即可空结单，不等线路、不再问库区、也不许领线路" do
      a = table_a
      b = table_b

      registry.apply(receipt(
        id: "回条-401",
        version: 4,
        columns: { warehouse: Outbound::EMPTY }
      ))

      expect(a.settled?).to be(true)
      expect(b.settled?).to be(false)
      expect(b.pending_columns).to eq([:route])

      signed_a = a.settle
      expect(signed_a).to be_a(Outbound::SignedTable)
      expect(signed_a.values).to eq(warehouse: nil)
      expect(signed_a.read_columns).to eq([:warehouse])

      warehouse_cell = signed_a.cell(:warehouse)
      expect(warehouse_cell.status).to eq(:empty)
      expect(warehouse_cell.empty?).to be(true)
      expect(warehouse_cell.version).to eq(4)
      expect(warehouse_cell.receipt_id).to eq("回条-401")
      expect(warehouse_cell.provenance).to be_a(Outbound::Provenance)
      expect(warehouse_cell.provenance.version).to eq(4)
      expect(warehouse_cell.provenance.receipt.id).to eq("回条-401")

      expect(registry.query_log).to be_empty
      expect { a.cell(:route) }.to raise_error(BatchLoader::Outbound::PermissionDenied)

      expect { b.settle }.to raise_error(BatchLoader::Outbound::IncompleteTable)
      expect(b.cell(:warehouse).status).to eq(:empty)
      expect(b.cell(:route).pending?).to be(true)
    end

    it "乙继续等线路那一栏，线路回了才结单，并保留两栏各自的回条溯源" do
      a = table_a
      b = table_b

      registry.apply(receipt(id: "R1", version: 4, columns: { warehouse: nil }))
      signed_a = a.settle

      registry.apply(receipt(id: "R2", version: 4, columns: { route: "沪线-07" }))
      expect(b.settled?).to be(true)
      signed_b = b.settle

      expect(signed_b.values).to eq(warehouse: nil, route: "沪线-07")
      expect(signed_b.read_columns).to eq(%i[warehouse route])
      expect(signed_b.cell(:warehouse).receipt_id).to eq("R1")
      expect(signed_b.cell(:route).status).to eq(:provided)
      expect(signed_b.cell(:route).value).to eq("沪线-07")
      expect(signed_b.cell(:route).version).to eq(4)
      expect(signed_b.cell(:route).provenance.receipt.id).to eq("R2")

      expect(signed_a.cell(:warehouse).provenance.receipt.id).to eq("R1")
    end

    it "按实际栏登记明确空、确无此栏、暂时没答三种结果" do
      table = described_class.new(
        page: "Q",
        version: 4,
        columns: { empty_col: :read, absent_col: :read, pending_col: :read, value_col: :read },
        registry: registry
      )

      registry.apply(receipt(id: "R3", version: 4, columns: {
        empty_col: Outbound::EMPTY,
        absent_col: Outbound::MISSING,
        pending_col: Outbound::PENDING,
        value_col: "库区-1"
      }))

      expect(table.cell(:empty_col).status).to eq(:empty)
      expect(table.cell(:absent_col).status).to eq(:absent)
      expect(table.cell(:absent_col).absent?).to be(true)
      expect(table.cell(:pending_col).status).to eq(:pending)
      expect(table.cell(:value_col).value).to eq("库区-1")
      expect(table.settled?).to be(false)
      expect(table.pending_columns).to eq([:pending_col])

      registry.apply(receipt(id: "R4", version: 4, columns: { pending_col: { status: :unanswered } }))
      expect(table.cell(:pending_col).status).to eq(:pending)

      registry.apply(receipt(id: "R5", version: 4, columns: { pending_col: { status: :provided, value: "补答" } }))
      expect(table.settled?).to be(true)
      signed = table.settle
      expect(signed.values).to eq(
        empty_col: nil,
        absent_col: nil,
        pending_col: "补答",
        value_col: "库区-1"
      )
      expect(signed.read_columns).to eq(%i[empty_col absent_col pending_col value_col])
      expect(signed.cell(:absent_col).provenance.receipt.id).to eq("R3")
    end

    it "接受符号与哈希形式的栏结果" do
      table = described_class.new(page: "Q", version: 4, columns: {
        a: :r, b: :r, c: :r, d: :r
      }, registry: registry)

      registry.apply(receipt(id: "R6", version: 4, columns: {
        a: :empty,
        b: :no_such_column,
        c: :unanswered,
        d: { empty: true }
      }))

      expect(table.cell(:a).status).to eq(:empty)
      expect(table.cell(:b).status).to eq(:absent)
      expect(table.cell(:c).status).to eq(:pending)
      expect(table.cell(:d).status).to eq(:empty)
    end
  end

  describe "共问与补问" do
    it "同一签收版、同一栏、同一取数许可的请求只问一次" do
      calls = []
      upstream = lambda do |query|
        calls << query
        receipt(id: "Z-#{query.columns.join("-")}", version: query.version, columns: {
          warehouse: Outbound::EMPTY
        })
      end
      shared = Outbound::Registry.new(upstream: upstream)

      a = table_a(registry: shared)
      b = table_b(registry: shared)

      coord_a = a.coordinate_for(:warehouse)
      coord_b = b.coordinate_for(:warehouse)
      expect(coord_a).to eq(coord_b)

      shared.flush!(coordinates: [coord_a, coord_b])

      expect(calls.size).to eq(1)
      expect(calls.first.columns).to eq([:warehouse])
      expect(calls.first.version).to eq(4)
      expect(calls.first.permission.name).to eq(:zone_read)
      expect(shared.read_log.size).to eq(1)
    end

    it "不同取数许可即使同栏也不共问" do
      calls = []
      upstream = lambda do |query|
        calls << query
        receipt(id: "Q-#{calls.size}", version: 4, columns: { warehouse: "V#{calls.size}" })
      end
      shared = Outbound::Registry.new(upstream: upstream)

      first = Outbound::Coordinate.new(page: "Q", version: 4, column: :warehouse, permission: :zone_read)
      second = Outbound::Coordinate.new(page: "Q", version: 4, column: :warehouse, permission: :other_read)
      shared.flush!(coordinates: [first, second])

      expect(calls.size).to eq(2)
      expect(calls.map { |query| query.permission.name }).to eq(%i[zone_read other_read])
    end

    it "懒读时两表共享一次库区查询，未答栏保留原请求且只补问未答栏" do
      calls = []
      upstream = lambda do |query|
        calls << query
        if query.columns.include?(:route)
          receipt(id: "ROUTE-1", version: 4, columns: { route: "线路-9" })
        else
          receipt(id: "ZONE-1", version: 4, columns: { warehouse: Outbound::EMPTY })
        end
      end
      shared = Outbound::Registry.new(upstream: upstream)
      a = table_a(registry: shared)
      b = table_b(registry: shared)

      expect(a.value(:warehouse)).to be_nil
      expect(b.value(:warehouse)).to be_nil
      expect(calls.count { |query| query.columns.include?(:warehouse) }).to eq(1)

      expect(b.settled?).to be(false)
      expect(b.pending_columns).to eq([:route])

      expect(b.value(:route)).to eq("线路-9")
      expect(calls.size).to eq(2)
      expect(calls.last.columns).to eq([:route])
      expect(calls.last.permission.name).to eq(:route_read)
      expect(calls.count { |query| query.columns.include?(:warehouse) }).to eq(1)

      expect(b.settle.values).to eq(warehouse: nil, route: "线路-9")
    end

    it "单元格由 BatchLoader 懒批处理驱动" do
      shared = Outbound::Registry.new(upstream: ->(query) {
        receipt(id: "BL-1", version: 4, columns: { warehouse: "仓-1" })
      })
      a = table_a(registry: shared)
      cell = a.cell(:warehouse)

      expect(BatchLoader === cell.batch_loader).to be(true)
      expect(cell.value).to eq("仓-1")
      expect(shared.query_log.size).to eq(1)
    end
  end

  describe "回条幂等" do
    it "同一回条重送不重复登记取数" do
      record = receipt(id: "DUP-1", version: 4, columns: { warehouse: "仓-A" })

      registry.apply(record)
      registry.apply(record)
      registry.apply(Outbound::Receipt.new(id: "DUP-1", page: "Q", version: 4, columns: { warehouse: "仓-A-新" }))

      expect(registry.read_count).to eq(1)
      expect(registry.record(table_a.coordinate_for(:warehouse)).value).to eq("仓-A")
      expect(registry.receipts.keys).to eq(["DUP-1"])
    end

    it "无编号的同一对象重送也不重复登记" do
      record = Outbound::Receipt.new(page: "Q", version: 4, columns: { warehouse: "仓-B" })
      registry.apply(record)
      registry.apply(record)
      expect(registry.read_count).to eq(1)
    end
  end

  describe "换册与版本乱序" do
    it "第 5 版先到只能结自己的请求，后来的第 4 版补正顶不掉第 5 版已签表" do
      table_v5 = described_class.new(
        name: "丙", page: "Q", version: 5,
        columns: { warehouse: :zone_read }, registry: registry
      )
      table_v4 = table_a

      registry.apply(receipt(id: "V5-回条", version: 5, columns: { warehouse: "第5版库区" }))

      expect(table_v4.settled?).to be(false)
      signed_v5 = table_v5.settle
      expect(signed_v5.values).to eq(warehouse: "第5版库区")
      expect(signed_v5.cell(:warehouse).version).to eq(5)
      expect(signed_v5.cell(:warehouse).receipt_id).to eq("V5-回条")

      registry.apply(receipt(id: "V4-补正", version: 4, columns: { warehouse: "第4版补正" }))

      expect(signed_v5.values).to eq(warehouse: "第5版库区")
      expect(signed_v5.cell(:warehouse).version).to eq(5)
      expect(signed_v5.cell(:warehouse).receipt_id).to eq("V5-回条")

      expect(registry.record(table_v5.coordinate_for(:warehouse)).value).to eq("第5版库区")

      signed_v4 = table_v4.settle
      expect(signed_v4.values).to eq(warehouse: "第4版补正")
      expect(signed_v4.cell(:warehouse).version).to eq(4)
      expect(signed_v4.cell(:warehouse).receipt_id).to eq("V4-补正")
    end

    it "不同版本的请求坐标与查询互不串扰" do
      calls = []
      upstream = lambda do |query|
        calls << query
        receipt(id: "V#{query.version}", version: query.version, columns: { warehouse: "仓#{query.version}" })
      end
      shared = Outbound::Registry.new(upstream: upstream)
      v4 = described_class.new(page: "Q", version: 4, columns: { warehouse: :r }, registry: shared)
      v5 = described_class.new(page: "Q", version: 5, columns: { warehouse: :r }, registry: shared)

      expect(v4.value(:warehouse)).to eq("仓4")
      expect(v5.value(:warehouse)).to eq("仓5")
      expect(calls.map(&:version)).to eq([4, 5])
    end

    it "for_version 返回指向另一册版的同契约视图" do
      a = table_a(version: 4)
      next_version = a.for_version(5)
      expect(next_version).not_to equal(a)
      expect(next_version.version).to eq(5)
      expect(next_version.column_names).to eq(a.column_names)
      expect(next_version.registry).to be(a.registry)
    end
  end

  describe "已签表快照与溯源" do
    it "已签表保留当时出仓值与实读栏，后续回条不改写快照" do
      a = table_a
      registry.apply(receipt(id: "S1", version: 4, columns: { warehouse: "原值" }))
      signed = a.settle

      registry.apply(receipt(id: "S2", version: 4, columns: { warehouse: "后来改值" }))

      expect(signed.values).to eq(warehouse: "原值")
      expect(signed.cell(:warehouse).value).to eq("原值")
      expect(signed.cell(:warehouse).receipt_id).to eq("S1")
      expect(a.signed_table).to be(signed)
      expect(a.settle).to be(signed)
    end

    it "未答栏不会被默认空伪装成已读" do
      a = described_class.new(
        page: "Q", version: 4,
        columns: { warehouse: :r, route: :route_r },
        registry: registry
      )
      registry.apply(receipt(id: "P1", version: 4, columns: { warehouse: Outbound::EMPTY }))

      expect(a.try_settle).to be_nil
      expect(a.signed_table).to be_nil
      route_cell = a.cell(:route)
      expect(route_cell.pending?).to be(true)
      expect(route_cell.read?).to be(false)
    end

    it "从出仓格可回到真正提供该栏的版本与回条" do
      b = table_b
      registry.apply(receipt(id: "TRACE-库区", version: 4, columns: { warehouse: Outbound::EMPTY }))
      registry.apply(receipt(id: "TRACE-线路", version: 4, columns: { route: { status: :provided, value: "X1" } }))
      signed = b.settle

      warehouse = signed[:warehouse]
      route = signed[:route]

      expect(warehouse.provenance.page.code).to eq("Q")
      expect(warehouse.provenance.version).to eq(4)
      expect(warehouse.provenance.receipt).to be_a(Outbound::Receipt)
      expect(warehouse.provenance.receipt.id).to eq("TRACE-库区")
      expect(route.provenance.receipt.id).to eq("TRACE-线路")
      expect(route.source_version).to eq(4)
      expect(route.source_receipt.id).to eq("TRACE-线路")
    end
  end

  describe "API 别名与默认收件簿" do
    it "提供等价的类与工厂入口" do
      expect(BatchLoader::OutboundTable).to eq(Outbound::Table)
      expect(BatchLoader::Outbound::Table).to eq(BatchLoader::OutboundTable)
      expect(BatchLoader::Outbound::Reconciler).to eq(Outbound::Registry)
      expect(BatchLoader::Reconciler).to eq(Outbound::Registry)
      expect(BatchLoader::OutboundReceipt).to eq(Outbound::Receipt)
      expect(BatchLoader::SignedTable).to eq(Outbound::SignedTable)
      expect(BatchLoader::LedgerPage.new(code: "Q").code).to eq("Q")
      expect(BatchLoader.outbound_table(page: "Q", columns: { a: :r })).to be_a(Outbound::Table)
    end

    it "未显式传入收件簿的多张表共享线程内默认簿" do
      Outbound::Registry.clear_current
      first = described_class.new(page: "Q", version: 4, columns: { warehouse: :zone_read })
      second = described_class.new(page: "Q", version: 4, columns: { warehouse: :zone_read, route: :route_read })

      expect(first.registry).to be(second.registry)
      first.registry.apply(receipt(id: "DEFAULT-1", version: 4, columns: { warehouse: Outbound::EMPTY }))
      expect(first.settled?).to be(true)
      expect(second.cell(:warehouse).status).to eq(:empty)
    end
  end
end
