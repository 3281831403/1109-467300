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

require 'base64'

module BSON
  class KeyedCatalog
    # A page-tail marker handed to a reader.
    #
    # A marker remembers the version the pages came from and every row of
    # the read prefix: its ordered line number, its original row number and
    # the protected BSON key bytes. That is everything needed to decide
    # whether a newer version still starts with the same read prefix.
    class Marker
      # One consumed row of the read prefix.
      class Entry
        # @return [ Integer ] The 1-based ordered line number in the book.
        attr_reader :position

        # @return [ Integer ] The original row number in the source catalog.
        attr_reader :row_number

        # @return [ String ] The protected BSON key sub-document bytes.
        attr_reader :credential

        # @param position [ Integer ] The 1-based ordered line number.
        # @param row_number [ Integer ] The original source row number.
        # @param credential [ String ] The protected BSON key bytes.
        def initialize(position:, row_number:, credential:)
          @position = position
          @row_number = row_number
          @credential = credential.dup.force_encoding(Encoding::BINARY).freeze
        end

        # @param other [ Entry ] The entry to compare with.
        #
        # @return [ true, false ] Whether the two entries are identical.
        def ==(other)
          other.is_a?(Entry) &&
            position == other.position &&
            row_number == other.row_number &&
            credential == other.credential
        end
        alias eql? ==

        # @return [ Hash ] A JSON-safe representation with base64 key bytes.
        def as_json
          {
            'position' => @position,
            'row_number' => @row_number,
            'credential' => Base64.strict_encode64(@credential)
          }
        end

        # Rebuild an entry from its {#as_json} representation.
        #
        # @param hash [ Hash ] The serialized entry.
        #
        # @return [ Entry ] The restored entry.
        def self.from_json(hash)
          new(
            position: hash['position'],
            row_number: hash['row_number'],
            credential: Base64.strict_decode64(hash['credential'])
          )
        end
      end

      # @return [ Object ] The version identifier recorded in the marker.
      attr_reader :version

      # @return [ Array<Entry> ] The consumed read prefix, in order.
      attr_reader :entries

      # @param version [ Object ] The version the pages came from.
      # @param entries [ Array<Entry> ] The consumed read prefix.
      def initialize(version:, entries:)
        @version = version
        @entries = entries.dup.freeze
      end

      # @return [ Integer ] How many rows have been consumed.
      def read_count
        @entries.length
      end

      # @return [ Entry, nil ] The last consumed row, if any.
      def last_entry
        @entries.last
      end

      # @param other [ Marker ] The marker to compare with.
      #
      # @return [ true, false ] Whether the two markers are identical.
      def ==(other)
        other.is_a?(Marker) &&
          version == other.version &&
          entries == other.entries
      end
      alias eql? ==

      # @return [ Hash ] A JSON-safe representation of the marker.
      def as_json
        {
          'version' => @version,
          'entries' => @entries.map(&:as_json)
        }
      end

      # @return [ String ] The marker serialized as JSON.
      def to_json(*args)
        as_json.to_json(*args)
      end

      # Rebuild a marker from its {#as_json} representation.
      #
      # @param hash [ Hash ] The serialized marker.
      #
      # @return [ Marker ] The restored marker.
      def self.from_json(hash)
        new(
          version: hash['version'],
          entries: hash['entries'].map { |entry| Entry.from_json(entry) }
        )
      end
    end
  end
end
