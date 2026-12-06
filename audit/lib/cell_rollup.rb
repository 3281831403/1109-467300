# frozen_string_literal: true

require "date"
require "fileutils"
require "json"
require "time"
require_relative "mini_csv"
require "active_support"
require "active_support/time"

require "active_record"
require "groupdate"
require_relative "../../lib/rollup"
require_relative "../../lib/rollup/model"
Rollup.extend(Rollup::Model)
ActiveRecord::Relation.include(Rollup::Model)
require_relative "../../lib/rollup/aggregator"
require_relative "../../lib/rollup/utils"

module PrivacyAudit
  # Recomputes the post-move-out Rollup cells from the raw meter-reading rows:
  #   * cell key = original electricity management area + LOCAL day boundary
  #   * only rows whose local timestamp truly falls in the cell are counted
  #   * empty (no rows) is kept distinct from true zero (rows, all readings 0)
  #   * positive-count counts strictly actual readings > 0
  # It then independently builds the same daily rollups through the rollups
  # gem on SQLite and cross-checks every cell.
  class CellAccounting
    attr_reader :rows, :cells, :time_zone_name, :rollup_match

    def initialize(root:, readings_csv:, scope_csv: nil, old_report_csv: nil,
                   time_zone_name: ENV.fetch("LOCAL_TZ", "Asia/Shanghai"),
                   sqlite_path: File.join(root, "audit", "out", "rollup_audit.sqlite3"))
      @root = root
      @readings_csv = readings_csv
      @scope_csv = scope_csv
      @old_report_csv = old_report_csv
      @time_zone_name = time_zone_name
      @time_zone = ActiveSupport::TimeZone[time_zone_name] or raise ArgumentError, "unknown time zone #{time_zone_name}"
      @sqlite_path = sqlite_path
      @rows = []
      @cells = []
      @rollup_match = {}
    end

    def load_rows!
      MiniCsv.read(@readings_csv).each do |record|
        reading = Integer(record[:reading])
        raise ArgumentError, "negative reading at #{record[:row_id]}" if reading.negative?

        local_time = Time.iso8601(record[:read_at]).in_time_zone(@time_zone)
        @rows << {
          row_id: record[:row_id],
          meter_id: record[:meter_id],
          area: record[:area],
          area_name: record[:area_name],
          read_at_utc: Time.iso8601(record[:read_at]).utc,
          read_at_local: local_time,
          local_day: local_time.to_date,
          reading: reading,
          positive: reading > 0
        }
      end
      @rows
    end

    # Ruby-side authoritative cell accounting.
    def compute_cells!
      grouped = @rows.group_by { |row| [row[:area], row[:local_day]] }

      scope_keys = load_scope_keys
      keys = (grouped.keys + scope_keys).uniq.sort_by { |area, day| [area, day] }

      @cells = keys.map do |area, day|
        cell_rows = grouped[[area, day]] || []
        area_name = cell_rows.map { |row| row[:area_name] }.reject(&:nil?).reject(&:empty?).first ||
                    (@area_names ||= load_area_names)[area] || area
        build_cell(area, day, cell_rows, area_name)
      end
      @cells
    end

    def reconcile_old_reports!
      return [] unless @old_report_csv && File.exist?(@old_report_csv)

      by_key = @cells.index_by { |cell| [cell[:area], cell[:local_day]] }
      mismatches = []
      MiniCsv.read(@old_report_csv).each do |record|
        day = Date.iso8601(record[:local_day])
        cell = by_key[[record[:area], day]]
        unless cell
          mismatches << {area: record[:area], local_day: record[:local_day], problem: "old report cell missing from recomputation"}
          next
        end
        old_total = Integer(record[:total])
        old_positive = Integer(record[:positive_count])
        if cell[:total] != old_total
          mismatches << {area: record[:area], local_day: record[:local_day], problem: "total mismatch",
                         old: old_total, recomputed: cell[:total]}
        end
        if cell[:positive_count] != old_positive
          mismatches << {area: record[:area], local_day: record[:local_day], problem: "positive count mismatch",
                         old: old_positive, recomputed: cell[:positive_count]}
        end
        cell[:old_total] = old_total
        cell[:old_positive_count] = old_positive
        cell[:old_table] = record[:table_name]
      end
      mismatches
    end

    # Runs sum / count / positive-count daily rollups per area through the
    # rollups gem (Groupdate local-day grouping) and compares with Ruby cells.
    def crosscheck_with_rollup!
      FileUtils.mkdir_p(File.dirname(@sqlite_path))
      File.delete(@sqlite_path) if File.exist?(@sqlite_path)

      ActiveRecord::Base.establish_connection(adapter: "sqlite3", database: @sqlite_path)
      connection = ActiveRecord::Base.connection
      connection.create_table(:meter_readings, force: true) do |table|
        table.string :meter_id
        table.string :area
        table.datetime :read_at
        table.integer :reading
      end
      connection.create_table(:rollups, force: true) do |table|
        table.string :name, null: false
        table.string :interval, null: false
        table.datetime :time, null: false
        table.float :value
      end
      connection.add_index :rollups, [:name, :interval, :time], unique: true

      meter_class = Class.new(ActiveRecord::Base) do
        extend Rollup::Model
        self.table_name = "meter_readings"
        self.rollup_column = :read_at
      end

      @rows.each do |row|
        meter_class.create!(
          meter_id: row[:meter_id],
          area: row[:area],
          read_at: row[:read_at_utc],
          reading: row[:reading]
        )
      end

      areas = @rows.map { |row| row[:area] }.uniq.sort
      series = {}
      areas.each do |area|
        scope = meter_class.where(area: area)
        scope.rollup("meter_sum_#{area}", interval: "day", column: :read_at,
                    time_zone: @time_zone_name, current: false) { |relation| relation.sum(:reading) }
        scope.rollup("meter_count_#{area}", interval: "day", column: :read_at,
                    time_zone: @time_zone_name, current: false)
        scope.rollup("meter_positive_#{area}", interval: "day", column: :read_at,
                    time_zone: @time_zone_name, current: false) do |relation|
          relation.where("reading > 0").count
        end

        series[area] = {
          sum: Rollup.series("meter_sum_#{area}", interval: "day"),
          count: Rollup.series("meter_count_#{area}", interval: "day"),
          positive: Rollup.series("meter_positive_#{area}", interval: "day")
        }
      end

      mismatches = []
      @cells.each do |cell|
        next if cell[:state] == "empty"
        area = cell[:area]
        day = cell[:local_day]
        rollup_sum = series.dig(area, :sum, day)
        rollup_count = series.dig(area, :count, day)
        rollup_positive = series.dig(area, :positive, day)

        ok = rollup_sum.to_i == cell[:total] &&
             rollup_count.to_i == cell[:row_count] &&
             rollup_positive.to_i == cell[:positive_count]
        @rollup_match[cell_key(cell)] = ok
        cell[:rollup_sum] = rollup_sum
        cell[:rollup_count] = rollup_count
        cell[:rollup_positive] = rollup_positive
        mismatches << {cell: cell_key(cell), ruby: {total: cell[:total], rows: cell[:row_count], positive: cell[:positive_count]},
                       rollup: {total: rollup_sum, rows: rollup_count, positive: rollup_positive}} unless ok
      end
      mismatches
    ensure
      ActiveRecord::Base.connection_pool.disconnect! if defined?(ActiveRecord::Base)
    end

    def write_cells_csv(path)
      headers = %w[area area_name local_day state row_count total positive_count band_standard
                   old_table old_total old_positive_count
                   rollup_sum rollup_row_count rollup_positive rollup_match]
      rows = @cells.map do |cell|
        [
          cell[:area], cell[:area_name], cell[:local_day].iso8601, cell[:state],
          cell[:row_count], cell[:total], cell[:positive_count],
          cell[:state] == "empty" ? nil : standard_band(cell[:total]),
          cell[:old_table], cell[:old_total], cell[:old_positive_count],
          cell[:rollup_sum], cell[:rollup_count], cell[:rollup_positive],
          @rollup_match[cell_key(cell)]
        ]
      end
      MiniCsv.write(path, headers, rows)
    end

    # Standard fixed integer bands actually used by the draft Rollup wording:
    # width-two closed buckets aligned to even lows: [0,1],[2,3],[4,5],...
    def self.standard_band(total)
      low = (total / 2) * 2
      "#{low}至#{low + 1}"
    end

    def standard_band(total)
      self.class.standard_band(total)
    end

    private

    def build_cell(area, day, cell_rows, area_name)
      if cell_rows.empty?
        {area: area, area_name: area_name, local_day: day, state: "empty",
         row_count: 0, total: nil, positive_count: nil}
      else
        total = cell_rows.sum { |row| row[:reading] }
        positive = cell_rows.count { |row| row[:positive] }
        state = total.zero? ? "true_zero" : "active"
        {area: area, area_name: area_name, local_day: day, state: state,
         row_count: cell_rows.size, total: total, positive_count: positive}
      end
    end

    def load_scope_keys
      return [] unless @scope_csv && File.exist?(@scope_csv)

      MiniCsv.read(@scope_csv).map do |record|
        [record[:area], Date.iso8601(record[:local_day])]
      end
    end

    def load_area_names
      names = {}
      @rows.each { |row| names[row[:area]] = row[:area_name] }
      names
    end

    def cell_key(cell)
      "#{cell[:area]}##{cell[:local_day].iso8601}"
    end
  end
end
