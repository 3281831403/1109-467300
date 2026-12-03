# frozen_string_literal: true
# rubocop:todo all

module BSON
  class Error

    # Exception raised when a BSON array (type 0x04) uses literal element keys
    # that do not form the canonical decimal sequence "0", "1", "2", ...
    # while decoding in strict array-index mode.
    #
    # The exception carries the routing details needed by a strict ingestion
    # gate: the path of the offending array within the frame, the literal key
    # that was actually written, the key that was expected at that ordinal,
    # and the byte position of the literal key inside the original frame.
    class ArrayIndexError < BSONDecodeError

      # @return [ String ] dotted/bracketed path from the frame root to the
      #   offending array, e.g. "$[0].values".
      attr_reader :array_path

      # @return [ String ] the literal index key as written in the frame,
      #   e.g. "02".
      attr_reader :seen_index

      # @return [ String ] the canonical decimal key expected at the ordinal,
      #   e.g. "1".
      attr_reader :expected_index

      # @return [ Integer ] zero-based byte offset of the offending key's
      #   first byte within the original frame.
      attr_reader :position

      # @return [ Integer ] zero-based byte offset of the element type byte,
      #   which sits one byte before the key.
      attr_reader :element_position

      alias_method :path, :array_path
      alias_method :array, :array_path
      alias_method :literal_index, :seen_index
      alias_method :seen, :seen_index
      alias_method :expected, :expected_index
      alias_method :offset, :position
      alias_method :key_position, :position

      # @param message [ String, nil ] optional prebuilt message.
      # @param array_path [ String ] path of the array within the frame.
      # @param seen_index [ String ] literal key found.
      # @param expected_index [ String ] canonical key expected.
      # @param position [ Integer ] key byte offset within the frame.
      # @param element_position [ Integer ] type-byte offset within the frame.
      def initialize(message = nil, array_path: nil, seen_index: nil,
                     expected_index: nil, position: nil, element_position: nil)
        @array_path = array_path
        @seen_index = seen_index
        @expected_index = expected_index
        @position = position
        @element_position = element_position
        super(message || build_message)
      end

      # A hash representation suitable for JSON review reports.
      #
      # @return [ Hash ] the structured report fields.
      def to_h
        {
          array_path: array_path,
          seen_index: seen_index,
          expected_index: expected_index,
          position: position,
          element_position: element_position,
          message: message
        }
      end

      private

      def build_message
        details = +"BSON array #{array_path.inspect} has a non-canonical literal " \
                   "index #{seen_index.inspect} at frame byte offset #{position}"
        details << " (element type byte at #{element_position})" unless element_position.nil?
        details << "; expected #{expected_index.inspect}. Strict array indexes must " \
                   'be the decimal natural numbers "0", "1", "2", ... in content ' \
                   'order: no skipped indexes, duplicates, or zero padding.'
        details.freeze
      end
    end
  end
end
