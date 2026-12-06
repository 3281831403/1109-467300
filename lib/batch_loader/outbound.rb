# frozen_string_literal: true

require "set"

class BatchLoader
  module Outbound
    class Error < StandardError; end

    class PermissionDenied < Error
      attr_reader :column, :table_name

      def initialize(column, table_name: nil)
        @column = column.to_sym
        @table_name = table_name
        label = table_name ? "outbound table #{table_name.inspect} " : "outbound table "
        super("#{label}is not permitted to read column #{@column.inspect}")
      end
    end

    class IncompleteTable < Error
      attr_reader :pending_columns

      def initialize(pending_columns)
        @pending_columns = pending_columns.map(&:to_sym).freeze
        super("outbound table cannot settle; unanswered columns: #{@pending_columns.map(&:inspect).join(", ")}")
      end
    end

    class OutcomeMarker
      attr_reader :status, :name

      def initialize(status, name)
        @status = status.to_sym
        @name = name.to_s
        freeze
      end

      def inspect
        "#<BatchLoader::Outbound::#{@name}>"
      end

      def to_s
        @name
      end
    end

    EMPTY = OutcomeMarker.new(:empty, "Empty")
    MISSING = OutcomeMarker.new(:absent, "MissingColumn")
    PENDING = OutcomeMarker.new(:pending, "Pending")

    RESOLVED_STATUSES = %i[empty absent provided].freeze

    module Payload
      EMPTY_TAGS = %i[empty explicit_empty blank null empty_value cleared].freeze
      ABSENT_TAGS = %i[absent missing missing_column no_column no_such_column
                       unknown_column column_missing not_present].freeze
      PENDING_TAGS = %i[pending unanswered waiting no_answer not_answered later].freeze
      TAG_STATUS = (EMPTY_TAGS.product([:empty]) + ABSENT_TAGS.product([:absent]) +
                    PENDING_TAGS.product([:pending])).to_h.freeze

      module_function

      def normalize(payload)
        case payload
        when OutcomeMarker
          [payload.status, nil]
        when NilClass
          [:empty, nil]
        when Hash
          normalize_hash(payload)
        when Symbol
          normalize_tag(payload)
        when String
          TAG_STATUS.key?(payload.to_sym) ? normalize_tag(payload.to_sym) : [:provided, payload]
        else
          [:provided, payload]
        end
      end

      def normalize_tag(tag)
        status = TAG_STATUS[tag]
        status ? [status, nil] : [:provided, tag]
      end

      def normalize_hash(hash)
        status_value = hash[:status] || hash["status"] || hash[:state] || hash["state"] ||
                       hash[:outcome] || hash["outcome"] || hash[:result] || hash["result"] ||
                       hash[:kind] || hash["kind"]
        if status_value
          status, = normalize(status_value)
          if status == :provided
            value = fetch_value(hash)
            [:provided, value]
          else
            [status, nil]
          end
        elsif truthy?(hash, :empty, "empty")
          [:empty, nil]
        elsif truthy?(hash, :missing, "missing") || truthy?(hash, :absent, "absent") ||
              truthy?(hash, :no_such_column, "no_such_column") || truthy?(hash, :no_column, "no_column")
          [:absent, nil]
        elsif truthy?(hash, :pending, "pending") || truthy?(hash, :unanswered, "unanswered")
          [:pending, nil]
        elsif hash.key?(:value) || hash.key?("value") || hash.key?(:data) || hash.key?("data")
          [:provided, fetch_value(hash)]
        else
          [:provided, hash]
        end
      end

      def fetch_value(hash)
        hash[:value] || hash["value"] || hash[:data] || hash["data"] || hash[:raw] || hash["raw"]
      end

      def truthy?(hash, *keys)
        keys.any? { |key| hash[key] == true }
      end
    end

    class Page
      attr_reader :code, :book

      def initialize(code:, book: nil)
        @code = code.to_s.freeze
        @book = book.nil? ? nil : book.to_s.freeze
        freeze
      end

      def self.coerce(value)
        return value if value.is_a?(Page)
        if value.is_a?(Hash)
          new(
            code: value[:code] || value["code"] || value[:page] || value["page"] ||
                  value[:page_code] || value["page_code"] || value[:pointer] || value["pointer"],
            book: value[:book] || value["book"] || value[:ledger] || value["ledger"]
          )
        else
          new(code: value)
        end
      end

      def key
        [@book, @code]
      end

      def ==(other)
        other.is_a?(Page) && key == other.key
      end
      alias eql? ==

      def hash
        key.hash
      end

      def to_s
        @book ? "#{@book}/#{@code}" : @code
      end
    end

    class Permission
      attr_reader :name

      def initialize(name)
        @name = name.to_sym
        freeze
      end

      def self.coerce(value)
        return value if value.is_a?(Permission)
        if value.is_a?(Hash)
          raw = value[:name] || value["name"] || value[:permission] || value["permission"] ||
                value[:scope] || value["scope"] || value[:grant] || value["grant"]
          new(raw)
        elsif value.respond_to?(:permission)
          coerce(value.permission)
        elsif value.respond_to?(:name) && !value.is_a?(String)
          new(value.name)
        else
          new(value)
        end
      end

      def ==(other)
        other.is_a?(Permission) && @name == other.name
      end
      alias eql? ==

      def hash
        @name.hash
      end

      def to_s
        @name.to_s
      end
    end

    class Coordinate
      attr_reader :page, :version, :column, :permission

      def initialize(page:, version:, column:, permission:)
        @page = Page.coerce(page)
        @version = version
        @column = column.to_sym
        @permission = Permission.coerce(permission)
        freeze
      end

      def self.coerce(value)
        return value if value.is_a?(Coordinate)
        case value
        when Array
          page, version, column, permission = value
          new(page: page, version: version, column: column, permission: permission)
        when Hash
          new(
            page: value[:page] || value["page"] || value[:page_code] || value["page_code"],
            version: value[:version] || value["version"] || value[:edition],
            column: value[:column] || value["column"],
            permission: value[:permission] || value["permission"] || value[:scope]
          )
        else
          raise ArgumentError, "cannot coerce #{value.inspect} into Coordinate"
        end
      end

      def key
        [@page.code, @version, @column, @permission.name]
      end

      def ==(other)
        other.is_a?(Coordinate) && key == other.key
      end
      alias eql? ==

      def hash
        key.hash
      end

      def to_h
        {
          page: @page.code,
          page_code: @page.code,
          version: @version,
          column: @column,
          permission: @permission.name
        }
      end

      def to_s
        "#{@page}@#{@version}##{@column}/#{@permission.name}"
      end
    end

    class Entry
      attr_reader :status, :value

      def initialize(status, value = nil)
        @status = status.to_sym
        @value = value
        freeze
      end

      def resolved?
        RESOLVED_STATUSES.include?(@status)
      end

      def empty?
        @status == :empty
      end

      def absent?
        @status == :absent
      end

      def pending?
        @status == :pending
      end

      def provided?
        @status == :provided
      end
    end

    class Receipt
      attr_reader :id, :receipt_id, :page, :version, :permission, :entries

      def initialize(*args, id: nil, receipt_id: nil, version: nil, edition: nil,
                    page: nil, page_code: nil, pointer: nil, permission: nil, scope: nil,
                    columns: nil, answers: nil, fields: nil, values: nil, entries: nil, **_extra)
        positional_id, positional_version, positional_page, positional_columns = args
        raw_id = id || receipt_id || positional_id
        @id = raw_id.nil? ? nil : raw_id.to_s
        @receipt_id = @id
        @version = version || edition || positional_version
        page_value = page || page_code || pointer || positional_page
        @page = Page.coerce(page_value) if page_value || positional_page
        permission_value = permission || scope
        @permission = Permission.coerce(permission_value) if permission_value
        column_map = columns || answers || fields || values || entries || positional_columns || {}
        @entries = normalize_entries(column_map)
        freeze
      end

      def self.coerce(receipt)
        return receipt if receipt.is_a?(Receipt)
        return from_hash(receipt) if receipt.is_a?(Hash)
        return from_hash(receipt.to_h) if receipt.respond_to?(:to_h)
        raise ArgumentError, "cannot coerce #{receipt.inspect} into Receipt"
      end

      def self.from_hash(hash)
        new(
          id: hash[:id] || hash["id"] || hash[:receipt_id] || hash["receipt_id"] || hash[:receipt] || hash["receipt"],
          version: hash[:version] || hash["version"] || hash[:edition] || hash["edition_number"] || hash[:revision],
          page: hash[:page] || hash["page"] || hash[:page_code] || hash["page_code"] ||
                hash[:ledger_page] || hash["ledger_page"] || hash[:pointer] || hash["pointer"],
          permission: hash[:permission] || hash["permission"] || hash[:scope] || hash["scope"],
          columns: hash[:columns] || hash["columns"] || hash[:answers] || hash["answers"] ||
                   hash[:fields] || hash["fields"] || hash[:values] || hash["values"]
        )
      end

      def column_names
        @entries.keys
      end

      def [](column)
        @entries[column.to_sym]
      end

      def each_entry
        return enum_for(:each_entry) unless block_given?
        @entries.each { |column, entry| yield(column, entry) }
      end

      def dedup_key
        (@id.nil? || @id.empty?) ? object_id : @id
      end

      private

      def normalize_entries(column_map)
        raise ArgumentError, "receipt columns must be a Hash" unless column_map.is_a?(Hash)
        column_map.each_with_object({}) do |(column, payload), memo|
          status, value = Payload.normalize(payload)
          memo[column.to_sym] = Entry.new(status, value)
        end.freeze
      end
    end

    class Query
      attr_reader :page, :version, :permission, :coordinates, :columns

      def initialize(page:, version:, permission:, coordinates:)
        @page = Page.coerce(page)
        @version = version
        @permission = Permission.coerce(permission)
        @coordinates = coordinates.to_a.dup.freeze
        @columns = @coordinates.map(&:column).uniq.freeze
        freeze
      end

      alias keys coordinates

      def to_h
        {
          page: @page.code,
          page_code: @page.code,
          version: @version,
          permission: @permission.name,
          columns: @columns
        }
      end

      def [](key)
        to_h[key.to_sym]
      end

      def inspect
        "#<BatchLoader::Outbound::Query #{to_h.inspect}>"
      end
    end

    class Reading
      attr_reader :status, :value, :receipt

      def initialize(status, value, receipt)
        @status = status.to_sym
        @value = value
        @receipt = receipt
        freeze
      end

      def resolved?
        RESOLVED_STATUSES.include?(@status)
      end

      def empty?
        @status == :empty
      end

      def absent?
        @status == :absent
      end

      def pending?
        @status == :pending
      end

      def provided?
        @status == :provided
      end
    end

    class Provenance
      attr_reader :page, :version, :receipt

      def initialize(page:, version:, receipt:)
        @page = page
        @version = version
        @receipt = receipt
        freeze
      end

      def receipt_id
        @receipt&.id
      end

      def to_s
        suffix = @receipt&.id ? "##{@receipt.id}" : ""
        "#{@page}@#{@version}#{suffix}"
      end
    end

    class ReadRecord
      attr_reader :receipt_id, :page, :version, :column, :permission, :status, :value

      def initialize(receipt:, coordinate:, entry:)
        @receipt_id = receipt&.id
        @page = coordinate.page.code
        @version = coordinate.version
        @column = coordinate.column
        @permission = coordinate.permission.name
        @status = entry.status
        @value = entry.value
        freeze
      end

      def to_h
        {
          receipt_id: @receipt_id,
          page: @page,
          version: @version,
          column: @column,
          permission: @permission,
          status: @status,
          value: @value
        }
      end
    end

    class Request
      attr_reader :coordinate
      attr_accessor :status, :value, :receipt

      def initialize(coordinate)
        @coordinate = coordinate
        @status = :pending
        @value = nil
        @receipt = nil
      end

      def resolved?
        RESOLVED_STATUSES.include?(@status)
      end

      def reading
        Reading.new(@status, @value, @receipt)
      end
    end

    class Registry
      NAMESPACE = :batch_loader_outbound_registry

      def self.ensure_current
        Thread.current[NAMESPACE] ||= new
      end

      def self.current
        Thread.current[NAMESPACE]
      end

      def self.clear_current
        Thread.current[NAMESPACE] = nil
      end

      attr_reader :query_log, :read_log, :receipts

      def initialize(upstream: nil, source: nil, fetcher: nil, query: nil, client: nil, &upstream_block)
        @upstream = upstream || source || fetcher || query || client || upstream_block
        @requests = {}
        @readings = {}
        @receipts = {}
        @processed_receipt_ids = Set.new
        @processed_receipt_objects = Set.new
        @query_log = []
        @read_log = []
        @mutex = Mutex.new
        @batch_block = nil
      end

      attr_writer :upstream

      def upstream
        @upstream
      end

      def batch_block
        @batch_block ||= lambda do |coordinates, loader, _args|
          sync_coordinates!(coordinates)
          coordinates.each do |coordinate|
            request = record(coordinate)
            loader.call(coordinate, request&.value)
          end
        end
      end

      def ensure_request(coordinate)
        coordinate = Coordinate.coerce(coordinate)
        @requests[coordinate] ||= Request.new(coordinate).tap { |request| hydrate(request) }
      end
      alias_method :ensure, :ensure_request

      def record(coordinate)
        @requests[Coordinate.coerce(coordinate)]
      end

      def state_for(coordinate)
        record(coordinate)&.status || :pending
      end

      def resolved?(coordinate)
        record(coordinate)&.resolved? == true
      end

      def value_for(coordinate)
        record(coordinate)&.value
      end

      def pending_coordinates
        @requests.values.reject(&:resolved?).map(&:coordinate)
      end

      def query_count
        @query_log.size
      end

      def read_count
        @read_log.size
      end

      def apply(receipt)
        receipt = Receipt.coerce(receipt)
        @mutex.synchronize do
          if already_processed?(receipt)
            return receipt
          end
          mark_processed(receipt)
          @receipts[receipt.id] = receipt if receipt.id

          receipt.each_entry do |column, entry|
            coordinate_for_reading = Coordinate.new(
              page: receipt.page || Page.new(code: "unknown"),
              version: receipt.version,
              column: column,
              permission: receipt.permission || Permission.new(column)
            )
            store_reading(receipt, column, entry)
            @read_log << ReadRecord.new(receipt: receipt, coordinate: coordinate_for_reading, entry: entry)
          end

          @requests.each_value { |request| hydrate(request) }
        end
        receipt
      end
      alias receive apply
      alias accept_receipt apply
      alias register_receipt apply
      alias deliver apply
      alias << apply

      def apply_all(receipts)
        Array(receipts).map { |receipt| apply(receipt) }
      end
      alias receive_all apply_all
      alias push_all apply_all

      def flush!(coordinates: nil, columns: nil, page: nil, version: nil)
        coordinates = select_coordinates(coordinates, columns: columns, page: page, version: version)
        requests = coordinates.map { |coordinate| ensure_request(coordinate) }
        pending = requests.reject(&:resolved?)

        pending.group_by { |request| group_key(request.coordinate) }.each_value do |group_requests|
          first = group_requests.first.coordinate
          query = Query.new(
            page: first.page,
            version: first.version,
            permission: first.permission,
            coordinates: group_requests.map(&:coordinate)
          )
          if @upstream
            @query_log << query
            Array(invoke_upstream(query)).each { |receipt| apply(receipt) }
          end
          group_requests.each { |request| hydrate(request) }
        end

        requests.each { |request| hydrate(request) }
        coordinates
      end

      alias flush flush!
      alias sync flush!
      alias load flush!
      alias fetch flush!
      alias refresh flush!
      alias poll flush!

      def sync_coordinates!(coordinates)
        flush!(coordinates: coordinates.to_a)
      end

      def reset!
        @mutex.synchronize do
          @requests.clear
          @readings.clear
          @receipts.clear
          @processed_receipt_ids.clear
          @processed_receipt_objects.clear
          @query_log.clear
          @read_log.clear
        end
        self
      end

      private

      def already_processed?(receipt)
        (receipt.id && @processed_receipt_ids.include?(receipt.id)) ||
          @processed_receipt_objects.include?(receipt.object_id)
      end

      def mark_processed(receipt)
        @processed_receipt_ids.add(receipt.id) if receipt.id
        @processed_receipt_objects.add(receipt.object_id)
      end

      def reading_key(page_code, version, column, permission_name)
        [page_code.to_s, version, column.to_sym, permission_name].freeze
      end

      def store_reading(receipt, column, entry)
        reading = Reading.new(entry.status, entry.resolved? ? entry.value : nil, receipt)
        if receipt.permission
          key = reading_key(receipt.page.code, receipt.version, column, receipt.permission.name)
          @readings[key] = reading
        else
          key = reading_key(receipt.page&.code, receipt.version, column, nil)
          @readings[key] = reading
        end
      end

      def hydrate(request)
        coordinate = request.coordinate
        exact = @readings[reading_key(coordinate.page.code, coordinate.version, coordinate.column, coordinate.permission.name)]
        broadcast = @readings[reading_key(coordinate.page.code, coordinate.version, coordinate.column, nil)]
        reading = exact || broadcast
        return unless reading
        return if reading.pending?

        request.status = reading.status
        request.value = reading.value
        request.receipt = reading.receipt
      end

      def group_key(coordinate)
        [coordinate.page.code, coordinate.version, coordinate.permission.name].freeze
      end

      def select_coordinates(coordinates, columns:, page:, version:)
        if coordinates
          Array(coordinates).map { |coordinate| Coordinate.coerce(coordinate) }
        else
          @requests.keys.select do |coordinate|
            (columns.nil || Array(columns).map(&:to_sym).include?(coordinate.column)) &&
              (page.nil || coordinate.page.code == Page.coerce(page).code) &&
              (version.nil || coordinate.version == version)
          end
        end
      end

      def invoke_upstream(query)
        if @upstream.respond_to?(:call)
          @upstream.call(query)
        elsif @upstream.respond_to?(:query)
          @upstream.query(query)
        elsif @upstream.respond_to?(:fetch)
          @upstream.fetch(query)
        else
          raise Error, "outbound upstream #{@upstream.inspect} does not respond to call, query or fetch"
        end
      end
    end

    class Cell
      attr_reader :table, :coordinate, :snapshot_reading

      def initialize(table:, coordinate:, reading: nil)
        @table = table
        @coordinate = coordinate
        @snapshot_reading = reading
        @synced = !reading.nil?
      end

      def column
        @coordinate.column
      end

      def page
        @coordinate.page
      end

      def permission
        @coordinate.permission
      end

      def registry
        @table.registry
      end

      def batch_loader
        @batch_loader ||= BatchLoader.for(@coordinate).batch(
          default_value: nil,
          key: @table.batch_group_key,
          &registry.batch_block
        )
      end

      def sync!
        return self if @synced
        batch_loader.__sync
        @synced = true
        self
      end

      def reading
        return @snapshot_reading if @snapshot_reading
        sync!
        request = registry.record(@coordinate)
        Reading.new(request&.status || :pending, request&.value, request&.receipt)
      end

      def status
        reading.status
      end

      def value
        reading.value
      end

      def receipt
        reading.receipt
      end

      def receipt_id
        receipt&.id
      end

      def version
        receipt&.version || @coordinate.version
      end

      def provenance
        Provenance.new(page: @coordinate.page, version: version, receipt: receipt)
      end

      alias source_version version
      alias source_receipt receipt
      alias trace provenance
      alias origin provenance

      def resolved?
        reading.resolved?
      end

      def read?
        resolved? && !receipt.nil?
      end

      def empty?
        reading.empty?
      end

      def absent?
        reading.absent?
      end

      def pending?
        reading.pending?
      end

      def provided?
        reading.provided?
      end

      def inspect
        "#<#{self.class} column=#{@coordinate.column.inspect} status=#{status.inspect} value=#{value.inspect} provenance=#{provenance.inspect}>"
      end
    end

    class SignedTable
      attr_reader :name, :page, :version, :cells, :values, :read_columns, :receipt_ids

      def self.build(table)
        cells = {}
        values = {}
        read_columns = []
        receipt_ids = []

        table.column_permissions.each_key do |column|
          coordinate = table.coordinate_for(column)
          request = table.registry.record(coordinate)
          reading = Reading.new(request&.status || :pending, request&.value, request&.receipt)
          cell = Cell.new(table: table, coordinate: coordinate, reading: reading)
          cells[column] = cell
          values[column] = cell.value
          read_columns << column if cell.read?
          receipt_ids << cell.receipt_id if cell.receipt_id
        end

        new(
          name: table.name,
          page: table.page,
          version: table.version,
          cells: cells,
          values: values,
          read_columns: read_columns,
          receipt_ids: receipt_ids
        )
      end

      def initialize(name:, page:, version:, cells:, values:, read_columns:, receipt_ids:)
        @name = name
        @page = page
        @version = version
        @cells = cells.freeze
        @values = values.freeze
        @read_columns = read_columns.freeze
        @receipt_ids = receipt_ids.freeze
        freeze
      end

      def cell(column)
        name = column.to_sym
        @cells[name] || raise(PermissionDenied.new(name, table_name: @name))
      end

      alias [] cell

      def value(column)
        cell(column).value
      end
      alias fetch value
      alias read value

      def column_names
        @cells.keys.dup.freeze
      end

      def receipts
        @cells.values.map(&:receipt).compact.uniq
      end

      def receipt_for(column)
        cell(column).receipt
      end

      def provenance_for(column)
        cell(column).provenance
      end

      def settled?
        true
      end
      alias signed? settled?
      alias closed? settled?
      alias complete? settled?

      def to_h
        @values.dup
      end

      def inspect
        "#<#{self.class} page=#{@page} version=#{@version} values=#{@values.inspect} read_columns=#{@read_columns.inspect}>"
      end
    end

    class Table
      attr_reader :name, :page, :version, :column_permissions, :registry, :upstream, :batch_group_key

      def initialize(
        name: nil,
        page: nil,
        ledger_page: nil,
        page_code: nil,
        pointer: nil,
        version: nil,
        edition: nil,
        version_number: nil,
        columns: nil,
        column_permissions: nil,
        permissions: nil,
        schema: nil,
        registry: nil,
        reconciler: nil,
        book: nil,
        coordinator: nil,
        receipt_book: nil,
        upstream: nil,
        source: nil,
        fetcher: nil,
        query: nil,
        client: nil,
        &upstream_block
      )
        @name = name
        page_value = page || ledger_page || page_code || pointer
        raise ArgumentError, "OutboundTable requires a fixed superior ledger page (page:)" if page_value.nil?
        @page = Page.coerce(page_value)
        @version = version || edition || version_number

        column_map = columns || column_permissions || permissions || schema || {}
        @column_permissions = normalize_columns(column_map)

        @registry = registry || reconciler || book || coordinator || receipt_book || Registry.ensure_current
        @upstream = upstream || source || fetcher || query || client || upstream_block
        @registry.upstream = @upstream if @upstream && @registry.upstream.nil?

        @batch_group_key = [@registry.object_id, @page.code, @version].freeze
        @snapshot = nil

        @column_permissions.each_key { |column| @registry.ensure_request(coordinate_for(column)) }
      end

      def self.build(page:, version: nil, name: nil, registry: nil, columns: {}, &dsl)
        column_map = columns.dup
        if block_given?
          builder = ColumnDSL.new(column_map)
          builder.instance_eval(&dsl)
          column_map = builder.columns
        end
        new(name: name, page: page, version: version, columns: column_map, registry: registry)
      end

      class ColumnDSL
        attr_reader :columns

        def initialize(columns)
          @columns = columns
        end

        def column(name, permission = name)
          @columns[name.to_sym] = permission
        end

        alias field column
      end

      def allowed?(column)
        @column_permissions.key?(column.to_sym)
      end
      alias permitted? allowed?
      alias can_read? allowed?
      alias allows? allowed?
      alias visible? allowed?

      def batch(upstream = nil, &block)
        @upstream ||= upstream || block
        @registry.upstream ||= @upstream if @upstream
        self
      end

      def column_names
        @column_permissions.keys.dup.freeze
      end
      alias allowed_columns column_names
      alias permitted_columns column_names
      alias visible_columns column_names
      alias fields column_names

      def coordinate_for(column)
        name = column.to_sym
        unless @column_permissions.key?(name)
          raise PermissionDenied.new(name, table_name: @name)
        end
        Coordinate.new(page: @page, version: @version, column: name, permission: @column_permissions[name])
      end

      def cell(column)
        Cell.new(table: self, coordinate: coordinate_for(column))
      end
      alias column_cell cell
      alias field_cell cell

      def [](column)
        cell(column)
      end

      def value(column)
        cell(column).value
      end
      alias read_column value
      alias fetch_value value
      alias get value

      def apply_receipt(receipt)
        @registry.apply(receipt)
      end
      alias receive_receipt apply_receipt
      alias deliver_receipt apply_receipt
      alias accept_receipt apply_receipt
      alias receive apply_receipt

      def <<(receipt)
        @registry.apply(receipt)
      end

      def pending_columns
        @column_permissions.keys.reject do |column|
          @registry.record(coordinate_for(column))&.resolved?
        end
      end
      alias unanswered_columns pending_columns
      alias missing_columns pending_columns

      def settled?
        pending_columns.empty?
      end
      alias complete? settled?
      alias signed? settled?
      alias closed? settled?
      alias finalized? settled?
      alias ready? settled?
      alias done? settled?

      def settle!
        @column_permissions.each_key { |column| cell(column).sync! }
        unless settled?
          raise IncompleteTable.new(pending_columns)
        end
        @snapshot ||= SignedTable.build(self)
        @snapshot
      end

      def settle
        settle!
      end
      alias sign settle!
      alias close settle!
      alias finalize settle!
      alias sign! settle!
      alias close! settle!

      def try_settle
        settle!
      rescue IncompleteTable
        nil
      end
      alias settle_if_ready try_settle
      alias sign_if_ready try_settle

      def signed_table
        @snapshot
      end
      alias snapshot signed_table
      alias settlement signed_table
      alias closed_table signed_table
      alias signed_snapshot signed_table

      def for_version(version)
        self.class.new(
          name: @name,
          page: @page,
          version: version,
          columns: @column_permissions,
          registry: @registry,
          upstream: @upstream
        )
      end
      alias with_version for_version

      def respond_to_missing?(method_name, include_private = false)
        @column_permissions.key?(method_name.to_sym) || super
      end

      def method_missing(method_name, *args, &block)
        if @column_permissions.key?(method_name.to_sym) && args.empty? && block.nil?
          cell(method_name).value
        else
          super
        end
      end

      def inspect
        "#<#{self.class} name=#{@name.inspect} page=#{@page} version=#{@version} columns=#{@column_permissions.keys.inspect} settled=#{settled?}>"
      end

      private

      def normalize_columns(column_map)
        pairs =
          case column_map
          when Hash
            column_map.to_a
          when Array
            column_map.map { |spec| [column_spec_name(spec), column_spec_permission(spec)] }
          else
            raise ArgumentError, "columns must be a Hash or Array, got #{column_map.inspect}"
          end

        pairs.each_with_object({}) do |(column, permission), memo|
          name = column.to_sym
          perm = Permission.coerce(permission.nil? ? name : permission)
          memo[name] = perm
        end.freeze
      end

      def column_spec_name(spec)
        case spec
        when Hash
          spec[:name] || spec["name"] || spec[:column] || spec["column"]
        else
          spec.respond_to?(:name) ? spec.name : spec
        end
      end

      def column_spec_permission(spec)
        case spec
        when Hash
          spec[:permission] || spec["permission"] || spec[:scope] || spec["scope"]
        else
          spec.respond_to?(:permission) ? spec.permission : nil
        end
      end
    end
  end

  OutboundTable = Outbound::Table

  Outbound::OutboundTable = Outbound::Table
  Outbound::Reconciler = Outbound::Registry
  Outbound::ReconciliationBook = Outbound::Registry
  Outbound::ReceiptBook = Outbound::Registry
  Outbound::Book = Outbound::Registry
  Outbound::LedgerBook = Outbound::Registry
  Outbound::LedgerPage = Outbound::Page
  Outbound::ColumnPermission = Outbound::Permission
  Outbound::RequestKey = Outbound::Coordinate
  Outbound::QueryKey = Outbound::Coordinate
  Outbound::Field = Outbound::Cell
  Outbound::Slot = Outbound::Cell
  Outbound::Ack = Outbound::Receipt
  Outbound::Reply = Outbound::Receipt
  Outbound::Slip = Outbound::Receipt
  Outbound::Voucher = Outbound::Receipt
  Outbound::Settlement = Outbound::SignedTable
  Outbound::ClosedTable = Outbound::SignedTable

  Receipt = Outbound::Receipt
  OutboundReceipt = Outbound::Receipt
  Ack = Outbound::Receipt
  Reply = Outbound::Receipt
  Cell = Outbound::Cell
  OutboundCell = Outbound::Cell
  Field = Outbound::Cell
  Registry = Outbound::Registry
  OutboundRegistry = Outbound::Registry
  Reconciler = Outbound::Registry
  ReconciliationBook = Outbound::Registry
  ReceiptBook = Outbound::Registry
  Book = Outbound::Registry
  SignedTable = Outbound::SignedTable
  OutboundSignedTable = Outbound::SignedTable
  Settlement = Outbound::SignedTable
  LedgerPage = Outbound::Page
  ColumnPermission = Outbound::Permission
  RequestKey = Outbound::Coordinate
  QueryKey = Outbound::Coordinate
  OutboundQuery = Outbound::Query
  OutboundProvenance = Outbound::Provenance

  def self.outbound_table(**options, &block)
    Outbound::Table.new(**options, &block)
  end

  def self.outbound(**options, &block)
    Outbound::Table.new(**options, &block)
  end

  def self.outbound_receipt(*args, **options)
    Outbound::Receipt.new(*args, **options)
  end
end
