# frozen_string_literal: true

module Roo
  class Excelx
    # One declaration's coverage result inside a queried window.
    class HyperlinkCoverage
      attr_reader :declaration, :claimed, :covered

      def initialize(declaration:, claimed:, covered:)
        @declaration = declaration
        @claimed = claimed
        @covered = covered
      end

      alias actual covered
      alias effective_count covered
      alias count covered
      alias gross_count claimed

      def index
        @declaration.index
      end

      def ref
        @declaration.ref
      end

      def target
        @declaration.target
      end

      def resolved?
        @declaration.resolved?
      end

      def to_h
        {
          index: index,
          position: index,
          ref: ref,
          reference: ref,
          rid: @declaration.rid,
          target: target,
          href: target,
          resolved: resolved?,
          valid: resolved?,
          claimed: @claimed,
          gross: @claimed,
          covered: @covered,
          actual: @covered,
          effective: @covered
        }
      end
    end

    # Result of auditing one window (a CellRange) against a HyperlinkAudit.
    #
    # The "covered" count is the number of window cells where this declaration
    # is the *effective* link: the last resolvable declaration in document
    # order whose range contains the cell. Later declarations override earlier
    # ones; unresolved (expired) declarations never win. The "claimed" count is
    # the raw geometric overlap before overrides.
    #
    # Counts are computed with coordinate compression over the range edges, so
    # neither the declarations nor the window are expanded into per-cell Hashes.
    class HyperlinkWindow
      attr_reader :audit, :range

      def initialize(audit, range)
        @audit = audit
        @range = range
        @coverage = build_coverage
        @counts = @coverage.each_with_object({}) do |entry, hash|
          hash[entry.index] = entry.covered
        end
      end

      # Array of HyperlinkCoverage, one per declaration in document order.
      def coverage
        @coverage
      end

      # { declaration_index => effective covered cell count }.
      def counts
        @counts
      end

      def coverage_for(index)
        @coverage.find { |entry| entry.index == index }
      end

      # Effective declaration at a coordinate inside the window, or nil.
      def effective_at(row, column)
        @audit.effective_declaration_at(row, column)
      end

      def cell_at(reference)
        coordinate = Roo::Utils.extract_coordinate(reference)
        effective_at(coordinate.row, coordinate.column)
      end

      # Every declaration whose raw range contains the coordinate, in document
      # order, including unresolved declarations (flagged via #resolved?).
      def declarations_at(row, column)
        @audit.declarations_at(row, column)
      end

      # Coordinate -> effective declaration for every cell of the window.
      # Materializes only the queried window; callers auditing a huge window
      # should use #counts / #effective_at instead.
      def cell_map
        @cell_map ||= @range.each_coordinate.each_with_object({}) do |coordinate, hash|
          hash[coordinate] = effective_at(coordinate.row, coordinate.column)
        end
      end

      def linked_cells
        cell_map.reject { |_, declaration| declaration.nil? }
      end

      def unlinked_coordinates
        cell_map.select { |_, declaration| declaration.nil? }.keys
      end

      def to_h
        {
          sheet: @audit.sheet_name,
          window: @range.to_h,
          counts: @counts,
          coverage: @coverage.map(&:to_h),
          cell_map: cell_map.each_with_object({}) do |(coordinate, declaration), hash|
            hash[reference_of(coordinate)] = declaration&.to_h
          end
        }
      end

      def to_json(*args)
        require 'json'
        to_h.to_json(*args)
      end

      def to_text
        lines = []
        lines << "Sheet: #{@audit.sheet_name}  Window: #{@range.to_reference} " \
                 "(#{@range.cell_count} cells)"
        lines << format('%-5s %-12s %-8s %-10s %-10s %s',
                       'index', 'ref', 'rid', 'claimed', 'covered', 'target')
        @coverage.each do |entry|
          lines << format('%-5d %-12s %-8s %-10d %-10d %s%s',
                          entry.index, entry.ref, entry.declaration.rid || '-',
                          entry.claimed, entry.covered, entry.target || '-',
                          entry.resolved? ? '' : ' [UNRESOLVED]')
        end
        broken = @audit.broken_declarations
        unless broken.empty?
          lines << ''
          lines << 'Unresolved relationships (reported at original position, ' \
                    'not counted as coverage):'
          broken.each do |declaration|
            lines << "  ##{declaration.index} #{declaration.ref} rId=#{declaration.rid.inspect} " \
                     "-> relationship not found in this sheet"
          end
        end
        lines << ''
        lines << "Unlinked cells in window: #{unlinked_coordinates.map { |c| reference_of(c) }.join(', ')}"
        lines.join("\n")
      end

      private

      def reference_of(coordinate)
        Roo::Utils.number_to_letter(coordinate.column) + coordinate.row.to_s
      end

      def build_coverage
        net_counts = compressed_net_counts
        @audit.declarations.map do |declaration|
          claimed = declaration.claimed_count_in(@range)
          HyperlinkCoverage.new(
            declaration: declaration,
            claimed: claimed,
            covered: net_counts[declaration.index] || 0
          )
        end
      end

      # Rectangle-overlay area attribution via edge compression.
      def compressed_net_counts
        resolvable = @audit.valid_declarations.select { |declaration| declaration.range }

        column_edges = [@range.first_column, @range.last_column + 1]
        row_edges = [@range.first_row, @range.last_row + 1]

        resolvable.each do |declaration|
          overlap = @range.intersection(declaration.range)
          next unless overlap

          column_edges << overlap.first_column << overlap.last_column + 1
          row_edges << overlap.first_row << overlap.last_row + 1
        end

        column_edges.sort!
        column_edges.uniq!
        row_edges.sort!
        row_edges.uniq!

        net_counts = Hash.new(0)
        (0...row_edges.size - 1).each do |row_edge_index|
          top_row = row_edges[row_edge_index]
          row_height = row_edges[row_edge_index + 1] - top_row

          (0...column_edges.size - 1).each do |column_edge_index|
            left_column = column_edges[column_edge_index]
            column_width = column_edges[column_edge_index + 1] - left_column
            area = row_height * column_width

            winner = resolvable.reverse.find do |declaration|
              declaration.range.contains?(top_row, left_column)
            end
            net_counts[winner.index] += area if winner
          end
        end

        net_counts
      end
    end
  end
end
