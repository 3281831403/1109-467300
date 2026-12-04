module Diffy
  class Compose
    # Line-level three-way merge.  Lines are aligned by their position inside
    # the registered material block, never by searching the document for the
    # most similar line elsewhere.
    class LineMerge
      ChangedLine = Struct.new(:text, :sources, :base_lines, keyword_init: true) do
        def to_h
          { :text => text, :sources => sources, :base_lines => base_lines }
        end
      end

      Conflict = Struct.new(:kind, :base_lines, :candidates, keyword_init: true) do
        def to_h
          { :kind => kind, :base_lines => base_lines, :candidates => candidates }
        end
      end

      Result = Struct.new(:lines, :line_details, :conflicts, keyword_init: true) do
        def to_h
          {
            :lines => lines,
            :line_details => line_details.map(&:to_h),
            :conflicts => conflicts.map(&:to_h),
          }
        end
      end

      def initialize(base_lines, revisions, base_first_line)
        @base_lines = base_lines
        @revisions = revisions
        @base_first_line = base_first_line
      end

      def call
        mappings = @revisions.map { |label, lines| [label, align(lines)] }
        merge_base_lines(mappings)
      end

      private

      def align(revision_lines)
        if revision_lines.length == @base_lines.length
          return {
            :rows => revision_lines.each_with_index.map { |text, index| [index, text] },
            :insertions => Hash.new { |hash, key| hash[key] = [] },
            :deleted => [],
            :length => @base_lines.length,
          }
        end

        base_index = 0
        revision_index = 0
        rows = []
        insertions = Hash.new { |hash, key| hash[key] = [] }
        deleted = []

        diff_lines(@base_lines, revision_lines).each do |line|
          prefix = line[0]
          text = line.end_with?("\n") ? line[0..-2] : line
          payload = text[1..] || ""
          case prefix
          when " "
            rows[base_index] = [revision_index, payload]
            base_index += 1
            revision_index += 1
          when "-"
            rows[base_index] = nil
            deleted << base_index
            base_index += 1
          when "+"
            insertions[base_index] << [revision_index, payload]
            revision_index += 1
          end
        end

        {
          :rows => rows,
          :insertions => insertions,
          :deleted => deleted,
          :length => @base_lines.length,
        }
      end

      def diff_lines(base, revision)
        Diffy::Diff.new(
          join_lines(base),
          join_lines(revision),
          :diff => "-U10000",
          :include_diff_info => false,
          :allow_empty_diff => true,
        ).to_s(:text).split("\n").reject { |line| line.start_with?("\\") }
      end

      def join_lines(lines)
        lines.empty? ? "" : lines.join("\n") + "\n"
      end

      def merge_base_lines(mappings)
        output = []
        details = []
        conflicts = []

        (0...@base_lines.length).each do |base_index|
          values = mappings.map do |label, mapping|
            if mapping[:deleted].include?(base_index)
              [label, :deleted]
            else
              row = mapping[:rows][base_index]
              row && [label, row[1]]
            end
          end
          present = values.compact
          base_text = @base_lines[base_index]
          physical = @base_first_line + base_index

          deletions = present.select { |_label, value| value == :deleted }
          kept = present.reject { |_label, value| value == :deleted }

          if present.empty?
            next
          end

          if kept.empty?
            next # deleted by every revision
          end

          if deletions.any?
            kept_changed = kept.reject { |_label, text| text == base_text }
            if kept_changed.any?
              candidates = values.each_with_object({}) do |(label, value), memo|
                memo[label] = {
                  :text => value == :deleted ? nil : value,
                  :deleted => value == :deleted,
                  :base_line => physical,
                }
              end
              conflicts << Conflict.new(
                :kind => :line,
                :base_lines => [physical],
                :candidates => candidates,
              )
              output << base_text
              details << ChangedLine.new(
                :text => base_text,
                :sources => [:"conflict"],
                :base_lines => [physical],
              )
            else
              next
            end
          else
            distinct = kept.map(&:last).uniq
            if distinct.length == 1
              adopted = kept.map(&:first)
              sources =
                if adopted.length == @revisions.length
                  [:"both"]
                else
                  adopted
                end
              output << kept.first.last
              details << ChangedLine.new(
                :text => kept.first.last,
                :sources => sources,
                :base_lines => [physical],
              )
            else
              changed = kept.reject { |_label, text| text == base_text }
              if changed.length == 1
                adopted = changed.map(&:first)
                output << changed.first.last
                details << ChangedLine.new(
                  :text => changed.first.last,
                  :sources => adopted,
                  :base_lines => [physical],
                )
              elsif changed.empty?
                output << base_text
                details << ChangedLine.new(
                  :text => base_text,
                  :sources => [:"both"],
                  :base_lines => [physical],
                )
              else
                candidates = kept.each_with_object({}) do |(label, text), memo|
                  memo[label] = { :text => text, :deleted => false, :base_line => physical }
                end
                conflicts << Conflict.new(
                  :kind => :line,
                  :base_lines => [physical],
                  :candidates => candidates,
                )
                output << base_text
                details << ChangedLine.new(
                  :text => base_text,
                  :sources => [:"conflict"],
                  :base_lines => [physical],
                )
              end
            end
          end

          insertions = merge_insertions(mappings, base_index, conflicts, physical)
          insertions.each do |text, sources|
            output << text
            details << ChangedLine.new(
              :text => text,
              :sources => sources,
              :base_lines => [],
            )
          end
        end

        insert_at_end = merge_insertions(mappings, @base_lines.length, conflicts, nil)
        insert_at_end.each do |text, sources|
          output << text
          details << ChangedLine.new(
            :text => text,
            :sources => sources,
            :base_lines => [],
          )
        end

        Result.new(:lines => output, :line_details => details, :conflicts => conflicts)
      end

      def merge_insertions(mappings, gap_index, conflicts, physical_line)
        groups = mappings.map do |label, mapping|
          [label, Array(mapping[:insertions][gap_index]).map(&:last)]
        end
        return [] if groups.all? { |_label, lines| lines.empty? }

        non_empty = groups.reject { |_label, lines| lines.empty? }
        texts = non_empty.flat_map { |_label, lines| lines }
        unique = texts.uniq

        if unique.length == 1
          sources = non_empty.map(&:first)
          sources = [:"both"] if non_empty.length == groups.length
          return [[unique.first, sources]]
        end

        if non_empty.length == 1
          label, lines = non_empty.first
          return lines.map { |text| [text, [label]] }
        end

        candidates = non_empty.flat_map do |label, lines|
          lines.map { |text| { :text => text, :base_line => physical_line } }
        end
        conflicts << Conflict.new(
          :kind => :insertion,
          :base_lines => physical_line ? [physical_line] : [],
          :candidates => candidates,
        )
        non_empty.flat_map do |label, lines|
          lines.map { |text| [text, [label]] }
        end
      end
    end
  end
end
