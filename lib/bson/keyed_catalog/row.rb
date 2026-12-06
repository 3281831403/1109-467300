# frozen_string_literal: true

# Copyright (C) 2026-present MongoDB Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

module BSON
  class KeyedCatalog
    # One sorted catalog row.
    #
    # A row keeps the original key sub-document (with its actual field write
    # order and any missing columns), the exact BSON bytes of that
    # sub-document as a protected credential, and one {Cell} per registered
    # column in registration order.
    class Row
      # @return [ Integer ] The row number in the source catalog.
      attr_reader :row_number

      # @return [ Hash ] The original key sub-document.
      attr_reader :source

      # @return [ String ] The exact BSON bytes of the key sub-document.
      attr_reader :credential

      # @return [ Array<Cell> ] The column cells in registration order.
      attr_reader :cells

      # Build a row from raw BSON bytes of a key sub-document.
      #
      # The supplied bytes are retained verbatim as the credential, so the
      # actual field write order and any missing columns are preserved even
      # though semantic comparisons only use the registered columns.
      #
      # @param bytes [ String, ByteBuffer ] The BSON key sub-document bytes.
      # @param row_number [ Integer ] The row number in the source catalog.
      # @param columns [ Array<String> ] The registered column field names.
      #
      # @return [ Row ] The decoded row.
      def self.from_bson(bytes, row_number, columns)
        binary = bytes.is_a?(ByteBuffer) ? bytes.to_s : bytes
        source = Document.from_bson(ByteBuffer.new(binary))
        new(source, row_number, columns, binary)
      end

      # @param source [ Hash ] The key sub-document of the row.
      # @param row_number [ Integer ] The row number in the source catalog.
      # @param columns [ Array<String> ] The registered column field names.
      # @param credential [ String, nil ] Precomputed BSON bytes, if any.
      def initialize(source, row_number, columns, credential = nil)
        @source = source
        @row_number = row_number
        @cells = columns.map { |field| Cell.from_source(source, field) }
        @credential = freeze_bytes(credential || source.to_bson.to_s)
      end

      # @param index [ Integer ] A registered column position.
      #
      # @return [ Cell ] The cell at that column.
      def cell(index)
        @cells[index]
      end

      # The legacy platform view: the original BSON key sub-document bytes.
      #
      # @return [ ByteBuffer ] A buffer positioned over the credential bytes.
      def bson_key
        ByteBuffer.new(@credential)
      end

      # The new platform view: the key sub-document as extended JSON.
      #
      # Only fields that were actually written appear in the result, so the
      # new platform can tell a missing column apart from an explicit null.
      # MinKey and MaxKey keep their extended JSON types, while ordinary
      # strings are passed through literally.
      #
      # @return [ BSON::Document ] The extended JSON key sub-document.
      def extended_json_key
        Document.new(@source).as_extended_json
      end

      # Semantic equality across the registered columns only.
      #
      # Field write order inside the source sub-document is intentionally
      # not considered here; it is protected separately by the credential.
      #
      # @param other [ Row ] The row to compare with.
      #
      # @return [ true, false ] Whether the rows are semantically equal.
      def ==(other)
        return false unless other.is_a?(Row)

        @cells.length == other.cells.length &&
          @cells.zip(other.cells).all? { |left, right| left == right }
      end
      alias eql? ==

      private

      def freeze_bytes(bytes)
        bytes.dup.force_encoding(Encoding::BINARY).freeze
      end
    end
  end
end
