require 'json'
require 'digest'
require 'csv'
require 'set'
require 'time'

require 'csvlint/error_message'
require 'csvlint/error_collector'
require 'csvlint/csvw/metadata_error'
require 'csvlint/csvw/number_format'
require 'csvlint/csvw/date_format'
require 'csvlint/csvw/property_checker'
require 'csvlint/csvw/column'
require 'csvlint/csvw/table'
require 'csvlint/csvw/table_group'
require 'csvlint/schema'

module Csvlint
  module Csvw

    # Lifecycle status of a foreign-key receipt while a CSVW table group is
    # delivered as shards and signed off with per-table completion seals
    # (收齐签条).
    module ReceiptStatus
      PENDING = :pending
      MISSING_PARENT = :missing_parent
      ONE_TO_ONE = :one_to_one
      MULTIPLE_PARENTS = :multiple_parents

      LABELS = {
        PENDING => "待核",
        MISSING_PARENT => "缺父",
        ONE_TO_ONE => "一对一",
        MULTIPLE_PARENTS => "多条父件"
      }.freeze

      ERROR_TYPES = {
        MISSING_PARENT => :unmatched_foreign_key_reference,
        MULTIPLE_PARENTS => :multiple_matched_rows
      }.freeze

      FINAL_STATUSES = [MISSING_PARENT, ONE_TO_ONE, MULTIPLE_PARENTS].freeze

      def self.final?(status)
        FINAL_STATUSES.include?(status)
      end

      def self.label(status)
        LABELS[status] || status.to_s
      end
    end

    class ReceiptError < StandardError; end

    # Exact location of one logical CSV record.  Coordinates are expressed in
    # the original table (原表) whenever the shard declares its original
    # position offsets; shard-local coordinates are kept as well.
    class ReceiptLocation
      attr_reader :table_url, :table_name, :origin, :shard_id, :shard_name,
                  :logical_row, :shard_logical_row,
                  :start_line, :end_line, :shard_start_line, :shard_end_line

      def initialize(attributes = {})
        attributes.each do |key, value|
          instance_variable_set(:"@#{key}", value)
        end
      end

      def physical_range
        [start_line, end_line]
      end

      def to_h
        {
          table: table_name,
          table_name: table_name,
          source_table: table_name,
          original_table: table_name,
          table_url: table_url,
          origin: origin,
          shard_id: shard_id,
          shard: shard_id ? { id: shard_id, name: shard_name } : nil,
          shard_name: shard_name,
          logical_row: logical_row,
          row: logical_row,
          logical_line: logical_row,
          shard_logical_row: shard_logical_row,
          start_line: start_line,
          end_line: end_line,
          physical_start_line: start_line,
          physical_end_line: end_line,
          start_physical_line: start_line,
          end_physical_line: end_line,
          physical_lines: [start_line, end_line],
          line_range: [start_line, end_line],
          shard_start_line: shard_start_line,
          shard_end_line: shard_end_line
        }
      end
      alias as_json to_h
    end

    # One logical record parsed out of a shard, with its physical span and
    # the CSVW-validated cell values.
    class ReceiptRow
      attr_reader :location, :raw_values, :values, :header, :parse_error,
                  :type_errors, :keys_by_edge

      def initialize(location, raw_values, values, options = {})
        @location = location
        @raw_values = raw_values || []
        @values = values || []
        @header = options[:header] || false
        @parse_error = options[:parse_error]
        @type_errors = options[:type_errors] || []
        @keys_by_edge = options[:keys_by_edge] || {}
      end

      def key_for(edge_index)
        @keys_by_edge[edge_index]
      end

      def remark
        @values[3] if @values.length > 3
      end

      def to_h
        {
          location: location.to_h,
          raw_values: raw_values,
          values: values,
          header: header,
          parse_error: parse_error,
          type_errors: type_errors.map(&:to_h)
        }
      end
    end

    # A parent-side record indexed under a composite key for one foreign-key
    # edge.  Every parent shard row gets its own entry so two delivered
    # 7/东 parent pieces remain separately queryable.
    class ParentReceipt
      attr_reader :edge_index, :key, :key_label, :row

      def initialize(edge_index, key, key_label, row)
        @edge_index = edge_index
        @key = key
        @key_label = key_label
        @row = row
      end

      def location
        row.location
      end

      def to_h
        location.to_h.merge(
          role: "parent",
          edge_index: edge_index,
          key: key,
          key_label: key_label
        )
      end
    end

    # The 回单 for a single child logical row against a single CSVW foreign-key
    # edge.  Status stays +pending+ (待核) until the referenced parent table
    # has its completion seal.
    class ForeignKeyReceipt
      attr_reader :id, :edge, :child_row, :key, :key_label, :status,
                  :parents, :seal, :note, :error_type

      def initialize(id:, edge:, child_row:, key:, key_label:, status:,
                     parents: [], seal: nil, note: nil)
        @id = id
        @edge = edge
        @child_row = child_row
        @key = key
        @key_label = key_label
        @status = status
        @parents = parents
        @seal = seal
        @note = note
        @error_type = ReceiptStatus::ERROR_TYPES[status]
      end

      def pending?
        status == ReceiptStatus::PENDING
      end

      def final?
        ReceiptStatus.final?(status)
      end

      def status_label
        ReceiptStatus.label(status)
      end

      def table_name
        location.table_name
      end

      def logical_row
        location.logical_row
      end

      def start_line
        location.start_line
      end

      def end_line
        location.end_line
      end

      def physical_range
        location.physical_range
      end

      def location
        child_row.location
      end

      def match_count
        parents.size
      end

      def to_h
        location_hash = location.to_h
        {
          id: id,
          kind: "foreign_key_receipt",
          receipt_kind: "foreign_key",
          status: status.to_s,
          status_symbol: status,
          status_label: ReceiptStatus.label(status),
          final: final?,
          pending: pending?,
          table: location_hash[:table],
          table_name: location_hash[:table_name],
          source_table: location_hash[:source_table],
          table_url: location_hash[:table_url],
          origin: location_hash[:origin],
          logical_row: location_hash[:logical_row],
          row: location_hash[:row],
          start_line: location_hash[:start_line],
          end_line: location_hash[:end_line],
          physical_start_line: location_hash[:physical_start_line],
          physical_end_line: location_hash[:physical_end_line],
          physical_lines: location_hash[:physical_lines],
          line_range: location_hash[:line_range],
          shard_id: location_hash[:shard_id],
          shard: location_hash[:shard],
          key: key,
          key_label: key_label,
          foreign_key: {
            index: edge[:index],
            referencing_columns: edge[:column_reference_names],
            referencing_column_numbers: edge[:referencing_columns].map(&:number),
            referenced_table: edge[:parent_table_name],
            referenced_table_url: edge[:parent_table_url],
            referenced_columns: edge[:reference_column_names]
          },
          match_count: match_count,
          parent_count: match_count,
          parents: parents.map(&:to_h),
          error_type: error_type && error_type.to_s,
          note: note
        }
      end
      alias as_json to_h
    end

    # Acknowledgment recorded for one ingested shard.  Re-delivering the same
    # shard (same id or same content/position fingerprint) increments
    # +delivery_count+ but never adds another set of rows or receipts.
    class ShardAck
      attr_reader :id, :table_name, :table_url, :path, :origin, :fingerprint,
                  :record_count, :header_values, :data_row_count,
                  :physical_line_count, :delivery_count, :extra

      def initialize(attributes = {})
        attributes.each do |key, value|
          instance_variable_set(:"@#{key}", value)
        end
        @delivery_count ||= 0
        @extra ||= {}
      end

      def record_delivery!
        @delivery_count += 1
        self
      end

      def duplicate?
        delivery_count > 1
      end

      def to_h
        {
          id: id,
          table: table_name,
          table_name: table_name,
          table_url: table_url,
          path: path,
          origin: origin,
          fingerprint: fingerprint,
          record_count: record_count,
          header: header_values,
          data_rows: data_row_count,
          physical_lines: physical_line_count,
          delivery_count: delivery_count,
          duplicate: duplicate?
        }
      end
      alias as_json to_h
    end

    # The per-table 收齐签条 (completion seal).  A header-only table can be
    # sealed with zero data rows; an unsealed table may still receive more
    # shards.
    class SealSlip
      attr_reader :id, :table_name, :table_url, :header_only, :shard_ids,
                  :received_at, :source, :delivery_count

      def initialize(attributes = {})
        attributes.each do |key, value|
          instance_variable_set(:"@#{key}", value)
        end
        @shard_ids ||= []
        @delivery_count ||= 0
      end

      def record_delivery!
        @delivery_count += 1
        self
      end

      def duplicate?
        delivery_count > 1
      end

      def to_h
        {
          id: id,
          table: table_name,
          table_name: table_name,
          table_url: table_url,
          header_only: header_only,
          shard_ids: shard_ids,
          received_at: received_at,
          source: source,
          delivery_count: delivery_count,
          duplicate: duplicate?
        }
      end
      alias as_json to_h
    end

    # Orchestrates sharded CSVW group intake.
    #
    #   ledger = Csvlint::Csvw::ReceiptLedger.new("csvw-metadata.json")
    #   ledger.add_shard(table: "parents.csv", path: "parents-001.csv", id: "p1")
    #   ledger.add_shard(table: "children.csv", path: "children-001.csv", id: "c1")
    #   ledger.receipts.map(&:status)            # => [:pending, :pending]
    #   ledger.add_shard(table: "parents.csv", path: "parents-002.csv", ...)
    #   ledger.add_seal(table: "parents.csv", id: "seal-1")
    #   ledger.receipts.map(&:status)            # => [:multiple_parents, ...]
    #   ledger.report                            # JSON-serialisable report
    class ReceiptLedger
      include Csvlint::ErrorCollector

      attr_reader :group, :base_dir, :shards, :seals, :edges, :metadata_source

      def initialize(metadata = nil, base_dir: nil)
        reset
        @base_dir = File.expand_path(base_dir || Dir.pwd)
        @shards = []
        @seals = []
        @shard_by_id = {}
        @shard_by_fingerprint = {}
        @seal_by_id = {}
        @seal_fingerprints = {}
        @rows_by_table = Hash.new { |hash, key| hash[key] = [] }
        @primary_key_index = {}
        @parent_entries_by_edge = {}
        @sealed_tables = {}
        @receipts = []
        @fk_errors = []
        @dirty = true
        @metadata_source = metadata
        @group = build_group(metadata)
        @edges = build_edges
      end

      # Load a manifest (JSON Hash, JSON string, path to a JSON manifest or a
      # bundle directory) and ingest every shard and seal it declares.
      def self.from_manifest(manifest, base_dir: nil)
        if manifest.is_a?(String) && File.directory?(manifest)
          return from_directory(manifest)
        end

        if manifest.is_a?(Hash)
          data = manifest
          dir = base_dir || Dir.pwd
        elsif manifest.respond_to?(:read)
          data = JSON.parse(manifest.read)
          dir = base_dir || Dir.pwd
        else
          path = File.expand_path(manifest.to_s)
          dir = base_dir || File.dirname(path)
          data = JSON.parse(File.binread(path))
        end

        ledger = new(manifest_metadata(data, dir), base_dir: dir)

        Array(data["shards"] || data[:shards]).each do |shard_descriptor|
          descriptor = stringify_descriptor(shard_descriptor)
          if descriptor["path"]
            descriptor["path"] = File.expand_path(descriptor["path"], dir)
          end
          ledger.add_shard(descriptor)
        end

        Array(data["seals"] || data[:seals]).each do |seal_descriptor|
          ledger.add_seal(stringify_descriptor(seal_descriptor))
        end

        Array(data["seal_files"] || data[:seal_files]).each do |seal_path|
          ledger.add_seal_slip(File.expand_path(seal_path.to_s, dir))
        end

        seal_dir = data["seal_dir"] || data[:seal_dir]
        if seal_dir
          pattern = File.expand_path("#{seal_dir}/*.{json,seal,txt}", dir)
          Dir.glob(pattern).sort.each { |slip_path| ledger.add_seal_slip(slip_path) }
        end

        ledger
      end

      # Load a delivery bundle directory.  Prefers an explicit
      # +receipt-manifest.json+ / +manifest.json+ inside the directory;
      # otherwise falls back to +csvw-metadata.json+, a +shards.json+ sidecar
      # and a +seals/+ directory convention.
      def self.from_directory(directory)
        dir = File.expand_path(directory)
        manifest_name = %w[receipt-manifest.json manifest.json receipts.json].find do |name|
          File.file?(File.join(dir, name))
        end
        return from_manifest(File.join(dir, manifest_name)) if manifest_name

        data = {}
        metadata_candidate = Dir.glob(File.join(dir, "*metadata*.json")).first ||
                             File.join(dir, "csvw-metadata.json")
        data["metadata"] = metadata_candidate if File.file?(metadata_candidate)

        sidecar = File.join(dir, "shards.json")
        if File.file?(sidecar)
          sidecar_data = JSON.parse(File.binread(sidecar))
          data = sidecar_data.is_a?(Hash) ? sidecar_data : { "shards" => sidecar_data }
          data["metadata"] ||= metadata_candidate if File.file?(metadata_candidate)
        else
          shard_paths = Dir.glob(File.join(dir, "shards", "*.csv")).sort +
                        Dir.glob(File.join(dir, "*.csv")).sort
          data["shards"] = shard_paths.map do |path|
            stem = File.basename(path, ".csv")
            inferred_table = stem.sub(/[-_]\d+.*\z/, "") + ".csv"
            { "id" => stem, "table" => inferred_table, "path" => path }
          end
        end

        seal_directory = File.join(dir, "seals")
        data["seal_dir"] = seal_directory if File.directory?(seal_directory)
        from_manifest(data, base_dir: dir)
      end

      def self.manifest_metadata(data, dir)
        inline = data["metadata_inline"] || data["metadata_json"] || data[:metadata_inline] || data[:metadata_json]
        return inline unless inline.nil? || inline.empty?

        reference = data["metadata"] || data[:metadata]
        return nil if reference.nil?
        reference = reference.to_s
        candidate = File.expand_path(reference, dir)
        File.file?(candidate) ? candidate : reference
      end

      # Ingest one local shard.  Accepts either a descriptor Hash (with
      # string or symbol keys) or keyword arguments:
      #
      #   add_shard(table: "parents.csv", path: "p1.csv", id: "p1",
      #             origin: "parents.csv", physical_offset: 0,
      #             logical_offset: 0, has_header: true)
      def add_shard(descriptor = nil, **options)
        desc = normalise_descriptor(descriptor || options)
        table_reference = require_value(desc, :table, "table")
        table_url, table = resolve_table(table_reference)
        raise ReceiptError, "unknown CSVW table #{table_reference.inspect}; known: #{group.tables.keys.inspect}" unless table

        raw = read_shard_bytes(desc)
        encoding_name = value_for(desc, :encoding, "encoding") ||
                        table.dialect && table.dialect["encoding"] || "UTF-8"
        raw = raw.dup.force_encoding(encoding_name) if raw.encoding == Encoding::ASCII_8BIT
        raw = raw.sub(/\A\uFEFF/, "")

        dialect = effective_dialect(table, desc)
        quote_char = dialect_value(dialect, "quoteChar", :quote_char, '"')
        col_sep = dialect_value(dialect, "delimiter", :delimiter, ",")

        explicit_id = value_for(desc, :id, "id", "shard_id", "receipt_id")
        origin = value_for(desc, :origin, "original", "source_name", "table_name") || display_name(table_url)
        shard_name = value_for(desc, :name, "shard_name") ||
                     (value_for(desc, :path, "file", "filename") && File.basename(value_for(desc, :path, "file", "filename").to_s)) ||
                     explicit_id
        physical_offset = integer_value(value_for(desc, :physical_offset, "line_offset", "physical_line_offset"), 0)
        logical_offset = integer_value(value_for(desc, :logical_offset, "row_offset", "logical_row_offset"), 0)
        has_header = boolean_value(value_for(desc, :has_header, "header", "includes_header"), nil)

        fingerprint_material = [
          table_url, origin, physical_offset, logical_offset,
          has_header.inspect, col_sep, quote_char, Digest::SHA256.hexdigest(raw.b)
        ].join("\u0000")
        fingerprint = Digest::SHA256.hexdigest(fingerprint_material)

        if explicit_id && @shard_by_id.key?(explicit_id)
          ack = @shard_by_id[explicit_id].record_delivery!
          @dirty = true
          return ack
        end
        if @shard_by_fingerprint.key?(fingerprint)
          ack = @shard_by_fingerprint[fingerprint].record_delivery!
          @dirty = true
          return ack
        end

        segments = split_logical_records(raw, quote_char)
        csv_options = {
          col_sep: col_sep.to_s,
          quote_char: quote_char.to_s,
          skip_blanks: false
        }

        header_values = nil
        data_row_count = 0

        segments.each_with_index do |segment, record_index|
          shard_logical_row = record_index + 1
          parsed_values, parse_error = parse_record(segment[:text], csv_options)

          is_header = decide_header(has_header, parsed_values, table)

          location = ReceiptLocation.new(
            table_url: table_url,
            table_name: display_name(table_url),
            origin: origin,
            shard_id: explicit_id,
            shard_name: shard_name,
            logical_row: shard_logical_row + logical_offset,
            shard_logical_row: shard_logical_row,
            start_line: segment[:start_line] + physical_offset,
            end_line: segment[:end_line] + physical_offset,
            shard_start_line: segment[:start_line],
            shard_end_line: segment[:end_line]
          )

          if is_header
            header_values = parsed_values
            validate_header_record(table, parsed_values)
            next
          end

          data_row_count += 1
          row = build_receipt_row(table, parsed_values, location, parse_error)
          @rows_by_table[table_url] << row
          index_row(table_url, table, row)
        end

        physical_line_count = raw.count("\n") + (raw.end_with?("\n") || raw.empty? ? 0 : 1)
        ack = ShardAck.new(
          id: explicit_id || "shard-#{fingerprint[0, 12]}",
          table_name: display_name(table_url),
          table_url: table_url,
          path: value_for(desc, :path, "file", "filename"),
          origin: origin,
          fingerprint: fingerprint,
          record_count: segments.length,
          header_values: header_values,
          data_row_count: data_row_count,
          physical_line_count: physical_line_count
        )
        ack.record_delivery!
        @shards << ack
        @shard_by_id[explicit_id] = ack if explicit_id
        @shard_by_fingerprint[fingerprint] = ack
        @dirty = true
        ack
      end
      alias receive_shard add_shard
      alias add_chunk add_shard
      alias ingest_shard add_shard

      # Record a per-table completion seal (收齐签条).  Re-delivering the same
      # slip is idempotent.
      def add_seal(descriptor = nil, **options)
        desc = normalise_descriptor(descriptor || options)
        table_reference = require_value(desc, :table, "table")
        table_url, _table = resolve_table(table_reference)
        raise ReceiptError, "unknown CSVW table #{table_reference.inspect}" unless table_url

        seal_id = value_for(desc, :id, "seal_id", "receipt_id")
        if seal_id && @seal_by_id.key?(seal_id)
          slip = @seal_by_id[seal_id].record_delivery!
          @sealed_tables[table_url] = slip
          @dirty = true
          return slip
        end

        rows = @rows_by_table[table_url]
        header_only = if desc.key?("header_only") || desc.key?(:header_only)
                        boolean_value(value_for(desc, :header_only, "headerOnly"), false)
                      else
                        rows.empty?
                      end
        shard_ids = Array(value_for(desc, :shard_ids, "shardIds", "shards")).map(&:to_s)
        fingerprint = ["seal", table_url, header_only, shard_ids.sort.join(",")].join("\u0000")

        if @seal_fingerprints.key?(fingerprint)
          slip = @seal_fingerprints[fingerprint].record_delivery!
          @sealed_tables[table_url] = slip
          @dirty = true
          return slip
        end

        slip = SealSlip.new(
          id: seal_id || "seal-#{Digest::SHA256.hexdigest(fingerprint)[0, 12]}",
          table_name: display_name(table_url),
          table_url: table_url,
          header_only: header_only,
          shard_ids: shard_ids,
          received_at: value_for(desc, :received_at, "at", "sealed_at"),
          source: value_for(desc, :source, "path")
        )
        slip.record_delivery!
        @seals << slip
        @seal_by_id[seal_id] = slip if seal_id
        @seal_fingerprints[fingerprint] = slip
        @sealed_tables[table_url] = slip
        @dirty = true
        slip
      end
      alias seal_table add_seal
      alias sign_off add_seal
      alias seal add_seal

      # Load a seal slip from a JSON file ({table, id, ...}) or a plain text
      # file naming the table (one table name per line, optionally `table: x`).
      def add_seal_slip(path)
        content = File.binread(path).force_encoding("UTF-8")
        if content.strip.start_with?("{")
          slip_data = JSON.parse(content)
          slip_data["path"] ||= path
          add_seal(slip_data)
        else
          slips = []
          content.each_line do |line|
            name = line.strip.sub(/\Atable\s*:\s*/i, "").sub(/\A["']|["']\z/, "")
            next if name.empty? || name.start_with?("#")
            slips << add_seal(table: name, source: path,
                              id: "seal-slip-#{File.basename(path)}:#{name}")
          end
          slips
        end
      end

      # All foreign-key receipts in deterministic edge/row order.  Recomputed
      # from the current shard store and seal state; pending receipts are
      # never promoted to unique before the parent is sealed.
      def receipts
        build_receipts
        @receipts
      end
      alias receipt_list receipts
      alias all_receipts receipts

      def pending_receipts
        receipts.select(&:pending?)
      end
      alias pending pending_receipts

      def final_receipts
        receipts.select(&:final?)
      end
      alias results final_receipts
      alias final_results final_receipts

      def receipts_for(table: nil, status: nil, key: nil)
        receipts.select do |receipt|
          next false if table && receipt.location.table_name != table.to_s &&
                        receipt.location.table_url != table &&
                        !receipt.location.table_url.end_with?("/#{table}")
          next false if status && receipt.status != status.to_sym
          next false if key && receipt.key_label != composite_label(key) && receipt.key != normalize_key(key)
          true
        end
      end

      # Every parent record currently indexed under a composite key, across
      # the foreign-key edges that reference its table.  Accepts an array of
      # key parts (["7", "东"]) or the slash label ("7/东").
      def parents_for(key_or_table, maybe_key = nil)
        table_reference = maybe_key.nil? ? nil : key_or_table
        key = maybe_key.nil? ? key_or_table : maybe_key
        wanted_label = composite_label(key)
        wanted_key = normalize_key(key)

        matches = []
        @edges.each do |edge|
          next if table_reference && !table_matches?(edge[:parent_table_url], table_reference)
          entries = @parent_entries_by_edge[edge[:index]]
          entries.each do |entry_key, parents|
            if composite_label(entry_key) == wanted_label || entry_key == wanted_key
              matches.concat(parents)
            end
          end
        end
        matches.uniq { |parent| [parent.location.table_url, parent.location.shard_id, parent.location.logical_row] }
      end
      alias parent_records parents_for

      def parent_map
        map = Hash.new { |hash, key| hash[key] = [] }
        @edges.each do |edge|
          @parent_entries_by_edge[edge[:index]].each do |key, parents|
            label = composite_label(key)
            parents.each do |parent|
              location_hash = parent.to_h
              identity = [
                hash_value(location_hash, :table_url),
                hash_value(location_hash, :shard_id),
                hash_value(location_hash, :logical_row)
              ]
              unless map[label].any? { |existing| same_parent?(existing, identity) }
                map[label] << location_hash
              end
            end
          end
        end
        map
      end

      def rows_for(table_reference)
        table_url, _table = resolve_table(table_reference)
        table_url ? @rows_by_table[table_url] : []
      end

      def sealed?(table_reference)
        table_url, _table = resolve_table(table_reference)
        table_url && @sealed_tables.key?(table_url)
      end

      def errors
        build_receipts if @dirty
        @errors + @fk_errors
      end

      def valid?
        receipts
        errors.empty?
      end

      # Full JSON-serialisable intake report: every pending or final receipt
      # carries the original table, logical row and start/end physical lines,
      # and the parent map lets each parent piece be looked up individually.
      def report
        current_receipts = receipts
        {
          "report" => "csvw-receipt",
          "generated_at" => Time.now.utc.iso8601,
          "metadata" => {
            "source" => @metadata_source,
            "tables" => group.tables.keys.map { |url| display_name(url) }
          },
          "base_dir" => @base_dir,
          "summary" => summary(current_receipts),
          "shards" => @shards.map(&:to_h),
          "seals" => @seals.map(&:to_h),
          "receipts" => current_receipts.map(&:to_h),
          "pending" => current_receipts.select(&:pending?).map(&:to_h),
          "final" => current_receipts.select(&:final?).map(&:to_h),
          "parents" => parent_map,
          "validation_errors" => errors.map { |error| error_to_h(error) },
          "warnings" => @warnings.map { |warning| error_to_h(warning) }
        }
      end

      def to_json(*_args)
        JSON.pretty_generate(report)
      end

      private

      def build_group(metadata)
        if metadata.nil?
          raise ReceiptError, "a CSVW table group metadata (TableGroup, JSON hash/string or metadata file path) is required"
        end
        case metadata
        when Csvlint::Csvw::TableGroup
          metadata
        when Hash
          base_url = "file://#{File.expand_path('csvw-metadata.json', @base_dir)}"
          Csvlint::Csvw::TableGroup.from_json(base_url, metadata)
        when String
          if File.file?(metadata)
            path = File.expand_path(metadata)
            Csvlint::Schema.load_from_string(path, File.binread(path))
          elsif metadata.lstrip.start_with?("{")
            base_url = "file://#{File.expand_path('csvw-metadata.json', @base_dir)}"
            Csvlint::Csvw::TableGroup.from_json(base_url, JSON.parse(metadata))
          else
            raise ReceiptError, "metadata must be a TableGroup, JSON hash/string or a path to a CSVW metadata file: #{metadata.inspect}"
          end
        else
          raise ReceiptError, "unsupported metadata #{metadata.class}"
        end
      end

      def build_edges
        edges = []
        group.tables.each do |child_url, table|
          table.foreign_keys.each_with_index do |foreign_key, fk_index|
            parent_table = foreign_key["referenced_table"]
            parent_url = group.tables.key(parent_table) ||
                         resolve_table(foreign_key["reference"] && foreign_key["reference"]["resource"])&.first
            edges << {
              index: edges.length,
              fk: foreign_key,
              fk_index: fk_index,
              child_table_url: child_url,
              child_table_name: display_name(child_url),
              parent_table_url: parent_url,
              parent_table_name: parent_table ? display_name(parent_url || parent_table.url) : nil,
              referencing_columns: Array(foreign_key["referencing_columns"]),
              referenced_columns: Array(foreign_key["referenced_columns"]),
              column_reference_names: Array(foreign_key["columnReference"]).map(&:to_s),
              reference_column_names: Array(foreign_key["reference"] && foreign_key["reference"]["columnReference"]).map(&:to_s)
            }
            @parent_entries_by_edge[edges.last[:index]] = Hash.new { |hash, key| hash[key] = [] }
          end
        end
        edges
      end

      def build_receipts
        @fk_errors = []
        built = []
        @edges.each do |edge|
          parent_seal = @sealed_tables[edge[:parent_table_url]]
          @rows_by_table[edge[:child_table_url]].each do |row|
            key = row.key_for(edge[:index])
            next if key.nil?
            matches = @parent_entries_by_edge[edge[:index]][key] || []
            status, note = classify(edge, key, matches, parent_seal)
            receipt = ForeignKeyReceipt.new(
              id: receipt_id(edge, row),
              edge: edge,
              child_row: row,
              key: key,
              key_label: composite_label(key),
              status: status,
              parents: matches,
              seal: parent_seal,
              note: note
            )
            built << receipt
            append_fk_error(edge, row, key, receipt) if ReceiptStatus::ERROR_TYPES.key?(status)
          end
        end
        @receipts = built
        @dirty = false
        built
      end

      def classify(edge, key, matches, parent_seal)
        label = composite_label(key)
        if parent_seal.nil?
          [
            ReceiptStatus::PENDING,
            "父表 #{edge[:parent_table_name]} 尚未交齐（无收齐签条），仍在接收分片；" \
            "当前键 #{label} 命中 #{matches.size} 条，即使只有一条也不能判定为唯一"
          ]
        else
          case matches.size
          when 0
            [ReceiptStatus::MISSING_PARENT,
             "父表 #{edge[:parent_table_name]} 已由签条 #{parent_seal.id} 收齐；组合键 #{label} 没有父件，判定实缺"]
          when 1
            [ReceiptStatus::ONE_TO_ONE,
             "父表 #{edge[:parent_table_name]} 已收齐；组合键 #{label} 一对一命中父件 #{matches.first.location.logical_row} 行"]
          else
            [ReceiptStatus::MULTIPLE_PARENTS,
             "父表 #{edge[:parent_table_name]} 已收齐；组合键 #{label} 命中 #{matches.size} 条父件（#{matches.map { |parent| parent.location.logical_row }.join("、")} 行），判定多条父件"]
          end
        end
      end

      def append_fk_error(edge, row, key, receipt)
        error_type = ReceiptStatus::ERROR_TYPES[receipt.status]
        colnum = edge[:referencing_columns].length == 1 ? edge[:referencing_columns][0].number : nil
        @fk_errors << Csvlint::ErrorMessage.new(
          error_type,
          :schema,
          row.location.logical_row,
          colnum,
          key,
          {
            "receipt_id" => receipt.id,
            "from" => { "url" => edge[:child_table_name], "columns" => edge[:column_reference_names] },
            "to" => { "url" => edge[:parent_table_name], "columns" => edge[:reference_column_names] },
            "parents" => receipt.parents.map(&:to_h)
          }
        )
      end

      def receipt_id(edge, row)
        loc = row.location
        "receipt:#{edge[:child_table_name]}:#{loc.shard_id || "shard"}:logical-#{loc.logical_row}:#{edge[:index]}"
      end

      def index_row(table_url, table, row)
        @edges.each do |edge|
          if edge[:parent_table_url] == table_url
            key = edge[:referenced_columns].map { |column| key_part(row.values[column.number - 1]) }
            @parent_entries_by_edge[edge[:index]][key] << ParentReceipt.new(
              edge[:index], key, composite_label(key), row
            )
          end
          if edge[:child_table_url] == table_url
            key = edge[:referencing_columns].map { |column| key_part(row.values[column.number - 1]) }
            row.keys_by_edge[edge[:index]] = key
          end
        end

        if table.primary_key && !table.primary_key.empty?
          primary_key = table.primary_key.map { |column| key_part(row.values[column.number - 1]) }
          index = @primary_key_index[table_url] ||= {}
          if index.key?(primary_key)
            previous = index[primary_key]
            colnum = table.primary_key.length == 1 ? table.primary_key[0].number : nil
            build_errors(
              :duplicate_key, :schema, row.location.logical_row, colnum,
              composite_label(primary_key),
              { "previous_logical_row" => previous.location.logical_row,
                "previous_shard_id" => previous.location.shard_id }
            )
          else
            index[primary_key] = row
          end
        end
      end

      def build_receipt_row(table, values, location, parse_error)
        validated = []
        type_errors = []
        table.columns.each_with_index do |column, index|
          raw_value = values[index] if values
          if raw_value.nil?
            validated << nil
            next
          end
          converted = column.validate(raw_value, location.logical_row)
          column.errors.each do |error|
            type_errors << error
            build_errors(error.type, error.category, location.logical_row, error.column,
                        error.content, error.constraints)
          end
          column.warnings.each do |warning|
            build_warnings(warning.type, warning.category, location.logical_row, warning.column,
                           warning.content, warning.constraints)
          end
          validated << converted
        end
        if values && values.length > table.columns.length
          build_errors(:too_many_values, :schema, location.logical_row, nil,
                       values[table.columns.length..-1].join(","), nil)
        end
        if parse_error
          build_errors(:invalid_csv_record, :structure, location.logical_row, nil,
                       parse_error, { "start_line" => location.start_line, "end_line" => location.end_line })
        end
        ReceiptRow.new(location, values, validated, parse_error: parse_error, type_errors: type_errors)
      end

      def validate_header_record(table, values)
        return unless values
        table.columns.each_with_index do |column, index|
          header_value = values[index]
          next if header_value.nil?
          column.validate_header(header_value.to_s, false)
          column.errors.each { |error| build_errors(error.type, :schema, 1, column.number, error.content, error.constraints) }
          column.warnings.each { |warning| build_warnings(warning.type, :schema, 1, column.number, warning.content, warning.constraints) }
        end
      end

      def split_logical_records(text, quote_char)
        records = []
        segments = []
        buffer = String.new
        line_number = 1
        segment_start = 1
        in_quotes = false
        characters = text.chars
        index = 0

        finish_record = lambda do |end_line|
          records << { text: buffer, start_line: segment_start, end_line: end_line } unless buffer.empty?
          buffer = String.new
        end

        while index < characters.length
          char = characters[index]
          if char == "\r" && characters[index + 1] == "\n"
            if in_quotes
              buffer << "\r\n"
              line_number += 1
            else
              finish_record.call(line_number)
              line_number += 1
              segment_start = line_number
            end
            index += 2
          elsif char == "\n" || char == "\r"
            if in_quotes
              buffer << char
              line_number += 1
            else
              finish_record.call(line_number)
              line_number += 1
              segment_start = line_number
            end
            index += 1
          elsif char == quote_char
            if in_quotes && characters[index + 1] == quote_char
              buffer << quote_char << quote_char
              index += 2
            else
              in_quotes = !in_quotes
              buffer << char
              index += 1
            end
          else
            buffer << char
            index += 1
          end
        end

        if !buffer.empty?
          records << { text: buffer, start_line: segment_start, end_line: line_number }
        elsif records.empty? && text.empty?
          records
        end
        records
      end

      def parse_record(text, csv_options)
        [CSV.parse_line(text, csv_options), nil]
      rescue CSV::MalformedCSVError => error
        [nil, error.message]
      end

      def decide_header(forced, values, table)
        return forced if !forced.nil?
        return false if values.nil? || values.empty?
        names = table.columns.map(&:name).compact
        return false if names.empty?
        cells = values.map { |value| value.nil? ? "" : value.to_s.strip }
        return true if cells.length == names.length &&
                       cells.each_with_index.all? { |cell, index| cell == names[index].to_s }
        return true if cells.length >= names.length &&
                       names.each_with_index.all? { |name, index| cells[index] == name.to_s }
        false
      end

      def read_shard_bytes(desc)
        content = value_for(desc, :content, :csv, :data, :text)
        return content.to_s if content
        path = value_for(desc, :path, :file, :filename)
        source = value_for(desc, :source)
        if path
          resolved = absolute_path?(path) ? path : File.expand_path(path, @base_dir)
          File.binread(resolved)
        elsif source.respond_to?(:read)
          source.rewind rescue nil
          source.read
        elsif source.is_a?(String)
          candidate = absolute_path?(source) ? source : File.expand_path(source, @base_dir)
          File.file?(candidate) ? File.binread(candidate) : source
        else
          raise ReceiptError, "shard descriptor requires :content, :path or a readable :source"
        end
      end

      def effective_dialect(table, desc)
        dialect = {}
        dialect.merge!(table.dialect || {}) if table&.dialect
        override = value_for(desc, :dialect)
        if override.is_a?(Hash)
          override.each { |key, value| dialect[key.to_s] = value }
        end
        dialect
      end

      def resolve_table(reference)
        return nil if reference.nil?
        key = reference.to_s
        if group.tables.key?(key)
          return [key, group.tables[key]]
        end

        normalized = normalize_uri_like(key)
        if group.tables.key?(normalized)
          return [normalized, group.tables[normalized]]
        end

        base_name = File.basename(key.sub(/\Afile:\/\//, ""))
        suffix = "/#{key.sub(/\Afile:\/\/\/?/, "")}"

        matches = []
        group.tables.each do |url, table|
          url_name = display_name(url)
          matches << [url, table] if url == key || url == normalized
          matches << [url, table] if url.end_with?(suffix) || url.end_with?("/#{key}")
          matches << [url, table] if !base_name.empty? && url_name == base_name
        end
        exact = matches.select { |url, _table| display_name(url) == base_name || url.end_with?("/#{key}") }
        return exact.first if exact.length == 1
        return matches.first if matches.length == 1
        return exact.first if exact.any?
        matches.first
      end

      def table_matches?(table_url, reference)
        url, _table = resolve_table(reference)
        url == table_url || table_url == reference.to_s
      end

      def display_name(table_url)
        return nil if table_url.nil?
        cleaned = table_url.to_s.sub(/\Afile:\/\/\/?/, "")
        File.basename(cleaned)
      end

      def normalize_uri_like(value)
        value.to_s.sub(/\Afile:\/*/, "file:///")
      end

      def key_part(value)
        if value.is_a?(Hash) && value.key?(:invalid)
          value[:invalid].to_s
        elsif value.nil?
          nil
        else
          value
        end
      end

      def normalize_key(key)
        return [] if key.nil?
        parts = key.is_a?(Array) ? key : key.split("/")
        parts.map { |part| integerish?(part) ? part.to_i : part.to_s }
      end

      def integerish?(value)
        value.is_a?(Integer) || (value.to_s =~ /\A-?\d+\z/)
      end

      def composite_label(key)
        Array(key).map { |part| part.nil? ? "" : part.to_s }.join("/")
      end

      def summary(receipts)
        counts = Hash.new(0)
        receipts.each { |receipt| counts[receipt.status] += 1 }
        {
          receipts: receipts.length,
          pending: counts[ReceiptStatus::PENDING],
          missing_parent: counts[ReceiptStatus::MISSING_PARENT],
          one_to_one: counts[ReceiptStatus::ONE_TO_ONE],
          multiple_parents: counts[ReceiptStatus::MULTIPLE_PARENTS],
          shards: @shards.length,
          delivered_shards: @shards.sum { |shard| shard.delivery_count },
          duplicate_deliveries: @shards.count(&:duplicate?),
          seals: @seals.length,
          sealed_tables: @sealed_tables.keys.map { |url| display_name(url) },
          open_tables: group.tables.keys.reject { |url| @sealed_tables.key?(url) }.map { |url| display_name(url) },
          errors: errors.length
        }
      end

      def error_to_h(error)
        {
          type: error.type,
          category: error.category,
          row: error.row,
          column: error.column,
          content: error.content,
          constraints: error.constraints
        }
      end

      def same_parent?(existing, identity)
        [
          hash_value(existing, :table_url),
          hash_value(existing, :shard_id),
          hash_value(existing, :logical_row)
        ] == identity
      end

      def hash_value(hash, key)
        return nil unless hash.is_a?(Hash)
        hash.key?(key) ? hash[key] : hash[key.to_s]
      end

      def absolute_path?(path)
        path.to_s.start_with?("/") || path.to_s =~ /\A[a-zA-Z]:[\\\/]/
      end

      def normalise_descriptor(descriptor)
        descriptor.is_a?(Hash) ? self.class.stringify_descriptor(descriptor) : {}
      end

      def self.stringify_descriptor(descriptor)
        return {} unless descriptor.is_a?(Hash)
        descriptor.each_with_object({}) do |(key, value), hash|
          hash[key.to_s] = value
        end
      end

      def stringify_descriptor(descriptor)
        self.class.stringify_descriptor(descriptor)
      end

      def value_for(desc, *keys)
        keys.each do |key|
          string_key = key.to_s
          symbol_key = key.to_sym
          return desc[string_key] if desc.key?(string_key) && !desc[string_key].nil?
          return desc[symbol_key] if desc.key?(symbol_key) && !desc[symbol_key].nil?
        end
        nil
      end

      def require_value(desc, *keys)
        value = value_for(desc, *keys)
        raise ReceiptError, "missing required descriptor value for #{keys.inspect}" if value.nil? || value.to_s.empty?
        value
      end

      def dialect_value(dialect, string_key, symbol_key, default)
        value = dialect[string_key] || dialect[symbol_key]
        value.nil? ? default : value
      end

      def integer_value(value, default)
        return default if value.nil? || value.to_s.empty?
        Integer(value) rescue default
      end

      def boolean_value(value, default)
        return default if value.nil?
        return value if value == true || value == false
        %w[true 1 yes y].include?(value.to_s.downcase)
      end
    end

    # Backwards-friendly aliases for the main entry point.
    ReceiptBook = ReceiptLedger
    IntakeReceipt = ReceiptLedger
    Receipt = ForeignKeyReceipt

    def self.receipt_report(manifest, **options)
      ReceiptLedger.from_manifest(manifest, **options).report
    end
  end
end
