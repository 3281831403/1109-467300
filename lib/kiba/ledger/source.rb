require_relative "matcher"

module Kiba
  module Ledger
    # Kiba source that reads the arrival ledger and the signature ledger
    # sequentially, aligns the two streams range by range with {Matcher},
    # and yields one {MatchResult} (or plain hash) per arrival in arrival
    # original order.  Downstream Kiba transforms receive already paired
    # rows, exactly as required by "配好两路再交变换器".
    #
    #   Kiba.run do
    #     source Kiba::Ledger::MatchingSource,
    #            arrival_book: arrival_rows,
    #            signature_book: signature_rows
    #     transform MyEnrichTransform
    #     destination MyDestination
    #   end
    #
    # Each book may be an Array of record objects / hashes or any object
    # responding to +each+ (including another Kiba source or a CSV source).
    class MatchingSource
      def initialize(arrival_book: nil, signature_book: nil,
                     arrivals: nil, signatures: nil,
                     arrival_source: nil, signature_source: nil,
                     left_book: nil, right_book: nil,
                     adjacency_limit: 1, row_mode: :result, matcher: nil)
        @arrival_book = arrival_book || arrivals || arrival_source || left_book
        @signature_book = signature_book || signatures || signature_source || right_book
        raise ArgumentError, "MatchingSource requires an arrival book" if @arrival_book.nil?
        raise ArgumentError, "MatchingSource requires a signature book" if @signature_book.nil?

        @adjacency_limit = adjacency_limit
        @row_mode = row_mode
        @matcher = matcher
      end

      def each
        return enum_for(:each) unless block_given?

        driver = Driver.new(
          @arrival_book,
          @signature_book,
          matcher: @matcher || Matcher.new(adjacency_limit: @adjacency_limit)
        )
        driver.each do |result|
          yield convert(result)
        end
      end

      def matcher
        @matcher ||= Matcher.new(adjacency_limit: @adjacency_limit)
      end

      private

      def convert(result)
        @row_mode == :hash ? result.to_h : result
      end
    end

    # Kiba transform for a single multiplexed stream whose rows are tagged with
    # their book of origin.  Feed rows as {Arrival}/{Signature} instances or
    # hashes carrying +:book+ / +"book"+ set to +:arrival+ / +:signature+
    # (aliases +:arrival_book+, +:到货+, +:signature_book+, +:签收+ also work).
    # Paired rows are emitted as ranges close; the final flush happens in
    # +close+, mirroring Kiba's aggregate-transform convention.
    class PairingTransform
      BOOK_TAGS = {
        arrival: %i[arrival arrival_book arrivals 到货 到货簿],
        signature: %i[signature signature_book signatures receipt receipt_book
                      签收 签收簿 回执]
      }.freeze

      def initialize(adjacency_limit: 1, row_mode: :result)
        @matcher = Matcher.new(adjacency_limit: adjacency_limit)
        @row_mode = row_mode
      end

      def process(row, &output)
        record, kind = split_tagged(row)
        if kind == :arrival
          @matcher.add_arrival(record)
        else
          @matcher.add_signature(record)
        end
        emit(@matcher.pump, &output)
        nil
      end

      def close(&output)
        emit(@matcher.finish, &output)
      end

      def matcher
        @matcher
      end

      private

      def emit(results, &output)
        results.each do |result|
          row = @row_mode == :hash ? result.to_h : result
          if output
            output.call(row)
          else
            yield row
          end
        end
      end

      def split_tagged(row)
        if row.is_a?(Arrival)
          return [row, :arrival]
        end
        if row.is_a?(Signature)
          return [row, :signature]
        end

        hash = row.is_a?(Hash) ? row : row.to_h
        tag = hash[:book] || hash["book"] || hash[:source_book] || hash["source_book"]
        kind = detect_kind(tag)
        if kind.nil?
          # Fall back to field heuristics: a correction/registered-only row is
          # a signature; a row without any signature marker is an arrival.
          kind = signature_like?(hash) ? :signature : :arrival
        end

        record = kind == :arrival ? RecordCoercion.arrival(hash) : RecordCoercion.signature(hash)
        [record, kind]
      end

      def detect_kind(tag)
        return nil if tag.nil?

        normalized = tag.to_s.strip.downcase
        BOOK_TAGS.each do |kind, tags|
          return kind if tags.any? { |candidate| candidate.to_s.downcase == normalized }
        end
        nil
      end

      def signature_like?(hash)
        hash.key?(:correction) || hash.key?("correction") ||
          hash.key?(:correction_mode) || hash.key?("correction_mode") ||
          hash.key?(:allowed_work_orders) || hash.key?("allowed_work_orders") ||
          hash.key?(:登记工单号) || hash.key?("登记工单号") ||
          hash.key?(:签收编号) || hash.key?("签收编号")
      end
    end
  end
end
