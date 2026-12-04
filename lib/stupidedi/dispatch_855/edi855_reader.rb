# frozen_string_literal: true

require "json"
require_relative "definition"

module Stupidedi
  module Dispatch855
    class Edi855Reader
      class ParseError < StandardError; end

      def self.config
        @config ||= Stupidedi::Config.default.tap do |config|
          config.transaction_set.register(
            "004010", "PR", "855", Definition::TRANSACTION_SET)
        end
      end

      def read(path)
        content = File.read(path)
        machine, result = Stupidedi::Parser.build(self.class.config)
          .read(Stupidedi::Reader.build(content))

        if result.respond_to?(:fatal?) && result.fatal?
          detail = result.respond_to?(:explain) ? result.explain.to_s : result.inspect
          raise ParseError, "cannot parse #{path}: #{detail}"
        end

        zipper = machine.zipper
        unless zipper.defined?
          raise ParseError, "cannot build parse tree for #{path}: #{zipper.fetch.inspect}"
        end
        root = zipper.fetch.root.node
        transaction_sets = []
        collect_nodes(root, Stupidedi::Values::TransactionSetVal) do |transaction_set|
          transaction_sets << transaction_set
        end

        if transaction_sets.empty?
          invalid = []
          collect_nodes(root, Stupidedi::Values::InvalidEnvelopeVal) do |node|
            invalid << node.inspect
          end
          collect_nodes(root, Stupidedi::Values::InvalidSegmentVal) do |node|
            invalid << node.inspect
          end
          raise ParseError, "no valid PR855 transaction set in #{path}: #{invalid.uniq.join('; ')}"
        end

        transaction_sets.map { |transaction_set| extract_document(path, transaction_set) }
      end

      def read_many(paths)
        paths.flat_map { |path| read(path) }
      end

      private

      def collect_nodes(node, klass, &block)
        return unless node.is_a?(klass) || node.respond_to?(:children)
        yield(node) if node.is_a?(klass)
        node.children.each { |child| collect_nodes(child, klass, &block) } if node.respond_to?(:children)
      end

      def segment_entries(node, path = [], entries = [])
        if node.is_a?(Stupidedi::Values::SegmentVal) ||
           node.is_a?(Stupidedi::Values::InvalidSegmentVal)
          entries << [node, path]
        elsif node.is_a?(Stupidedi::Values::LoopVal)
          node.children.each do |child|
            segment_entries(child, path + [node.definition.id], entries)
          end
        elsif node.respond_to?(:children)
          node.children.each { |child| segment_entries(child, path, entries) }
        end
        entries
      end

      def extract_document(path, transaction_set)
        entries = segment_entries(transaction_set)
        invalid_segments = entries.select { |segment, _| segment.is_a?(Stupidedi::Values::InvalidSegmentVal) }
        unless invalid_segments.empty?
          raise ParseError, "invalid 855 segments in #{path}: #{invalid_segments.map(&:first).map(&:to_s).join('; ')}"
        end

        st = entries.find { |segment, _| segment.id == :ST }&.first
        bak = entries.find { |segment, _| segment.id == :BAK }&.first
        header_refs = entries.select { |segment, path| segment.id == :REF && path.empty? }.map(&:first)

        revision_reference = header_refs.map { |segment| element_value(segment, 2) }.compact
          .find { |value| value.match?(/\AREV-\d+\z/i) }
        revision = parse_revision(revision_reference)

        document = {
          "source_path" => path,
          "source_file" => File.basename(path),
          "control_number" => st ? element_value(st, 2) : nil,
          "purpose_code" => bak ? element_value(bak, 1) : nil,
          "ack_type_code" => bak ? element_value(bak, 2) : nil,
          "po_number" => bak ? element_value(bak, 3) : nil,
          "document_date" => bak ? normalize_date(element_value(bak, 4)) : nil,
          "revision_reference" => revision_reference,
          "revision" => revision,
          "lines" => []
        }

        po1_positions = entries.each_with_index
          .select { |(segment, path), _| segment.id == :PO1 && path.map(&:to_s).include?("PO1") }
          .map(&:last)

        po1_positions.each_with_index do |position, line_index|
          end_position = po1_positions[line_index + 1] || entries.size
          group = entries[position...end_position].map(&:first)
          po1 = group.first
          document["lines"] << extract_line(document, po1, group.drop(1), line_index + 1)
        end

        document
      end

      def extract_line(document, po1, segments, line_sequence)
        line_number = element_value(po1, 1).to_s
        product_qualifier = element_value(po1, 6)
        product_id = element_value(po1, 7)
        if product_qualifier && product_id.nil?
          product_id = product_qualifier
          product_qualifier = nil
        end

        line = {
          "line_number" => line_number,
          "line_sequence" => line_sequence,
          "ordered_quantity" => number_value(element_value(po1, 2)),
          "uom" => element_value(po1, 3),
          "price_basis_code" => element_value(po1, 5),
          "product_qualifier" => product_qualifier,
          "sku" => product_id,
          "description" => product_id,
          "pack_allowances" => [],
          "acknowledgments" => []
        }

        ack_index = 0
        segments.each_with_index do |segment, segment_index|
          case segment.id
          when :PO4
            line["pack_allowances"] << {
              "pieces_per_package" => number_value(element_value(segment, 1)),
              "outer_pack" => number_value(element_value(segment, 2)),
              "package_uom" => element_value(segment, 3),
              "segment_index" => segment_index
            }
          when :ACK
            ack_index += 1
            qualifier = element_value(segment, 7)
            outer_from_pair = element_value(segment, 8)
            if qualifier && outer_from_pair.nil?
              outer_from_pair = qualifier
              qualifier = nil
            end

            ack_id = "#{document['po_number']}-R#{document['revision'] || document['control_number']}-L#{line_number}-A#{ack_index}"
            line["acknowledgments"] << {
              "ack_id" => ack_id,
              "segment_index" => ack_index,
              "status_code" => element_value(segment, 1),
              "reported_quantity" => number_value(element_value(segment, 2)),
              "uom" => element_value(segment, 3),
              "date_qualifier" => element_value(segment, 4),
              "effective_date" => normalize_date(element_value(segment, 5)),
              "reference_number" => element_value(segment, 6),
              "batch_number" => element_value(segment, 6),
              "product_qualifier" => qualifier,
              "outer_package" => outer_from_pair,
              "product_id" => outer_from_pair,
              "revision" => document["revision"],
              "source_file" => document["source_file"],
              "source_control_number" => document["control_number"]
            }
          end
        end

        line
      end

      def element_value(segment, index)
        element = segment.element(index)
        return nil if element.nil?
        return nil if element.respond_to?(:empty?) && element.empty?

        if element.respond_to?(:value) && !element.value.nil?
          value = element.value
          return value.is_a?(Date) ? value.iso8601 : value
        end

        text = element.to_s
        text.empty? ? nil : text
      rescue ArgumentError
        nil
      end

      def number_value(value)
        return nil if value.nil?
        BigDecimal(value.to_s)
      end

      def normalize_date(value)
        return nil if value.nil?
        text = value.to_s
        if text.match?(/\A\d{8}\z/)
          "#{text[0, 4]}-#{text[4, 2]}-#{text[6, 2]}"
        elsif text.match?(/\A\d{6}\z/)
          "20#{text[0, 2]}-#{text[2, 2]}-#{text[4, 2]}"
        else
          text[0, 10]
        end
      end

      def parse_revision(reference)
        return nil unless reference
        match = reference.match(/REV-(\d+)/i)
        match ? match[1].to_i : nil
      end
    end
  end
end
