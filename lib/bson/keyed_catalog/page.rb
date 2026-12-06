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
    # One page of rows handed to a reader, plus the next resume marker.
    #
    # The same page serves both platforms: the legacy one reads BSON key
    # sub-document bytes, the new one reads extended JSON key sub-documents.
    class Page
      # @return [ Object ] The version the page was read from.
      attr_reader :version_id

      # @return [ Array<Row> ] The rows on this page, in sorted order.
      attr_reader :rows

      # @return [ Marker ] The marker to present when reading the next page.
      attr_reader :next_marker

      # @param version [ Version ] The version this page belongs to.
      # @param rows [ Array<Row> ] The rows on this page.
      # @param previous_marker [ Marker, nil ] The marker presented before
      #   this page, if any.
      def initialize(version, rows, previous_marker = nil)
        @version_id = version.id
        @rows = rows
        @next_marker = build_marker(version, rows, previous_marker)
      end

      # The legacy platform view: one BSON key sub-document per row, as the
      # exact bytes of the source sub-document.
      #
      # @return [ Array<String> ] The BSON key sub-document bytes per row.
      def bson_keys
        @rows.map(&:credential)
      end

      # The new platform view: one extended JSON key sub-document per row.
      #
      # @return [ Array<BSON::Document> ] The extended JSON keys per row.
      def extended_json_keys
        @rows.map(&:extended_json_key)
      end

      # @return [ true, false ] Whether this page contains no rows.
      def empty?
        @rows.empty?
      end

      private

      def build_marker(version, rows, previous_marker)
        entries = if previous_marker
                    previous_marker.entries.dup
                  else
                    []
                  end

        start_position = entries.length + 1
        rows.each_with_index do |row, index|
          entries << Marker::Entry.new(
            position: start_position + index,
            row_number: row.row_number,
            credential: row.credential
          )
        end

        Marker.new(version: version.id, entries: entries)
      end
    end
  end
end
