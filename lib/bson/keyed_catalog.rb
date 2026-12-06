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

require 'bson/keyed_catalog/error'
require 'bson/keyed_catalog/ordering'
require 'bson/keyed_catalog/cell'
require 'bson/keyed_catalog/row'
require 'bson/keyed_catalog/marker'
require 'bson/keyed_catalog/version'
require 'bson/keyed_catalog/divergence'
require 'bson/keyed_catalog/page'

module BSON
  # A catalog of rows identified by a two-column BSON composite key, served
  # to two platforms from one ordered book.
  #
  # The legacy platform reads each key as the raw bytes of its BSON key
  # sub-document; the new platform reads the same key as extended JSON. Both
  # platforms page through the exact same sorted rows through a single resume
  # entry, {#read_page}.
  #
  # Rows are ordered by the registered columns in registration order. Within
  # a column the order is MinKey, missing column, explicit null, ordinary
  # strings (compared by their UTF-8 bytes), MaxKey. Rows equal on every
  # column keep their original row number order.
  #
  # New versions are published atomically: a correction that fails while it
  # is being built never replaces the previous version, which stays fully
  # readable. Every published version is retained so a reader holding an old
  # page-tail marker can finish against the version it started with.
  class KeyedCatalog
    # @param columns [ Array<String, Symbol> ] The key column field names in
    #   semantic comparison order.
    def initialize(columns)
      fields = Array(columns).map(&:to_s)
      if fields.empty? || fields.any?(&:empty?)
        raise Error, 'at least one key column must be registered'
      end
      if fields.uniq.length != fields.length
        raise Error, "key columns must be unique: #{fields.inspect}"
      end

      @columns = fields.freeze
      @mutex = Mutex.new
      @versions = {}
      @version_order = []
      @current = nil
    end

    # @return [ Array<String> ] The registered column field names.
    attr_reader :columns

    # @return [ Object, nil ] The identifier of the current version.
    def current_version_id
      @mutex.synchronize { @current && @current.id }
    end

    # @return [ Array<Object> ] All published version identifiers, oldest
    #   first.
    def version_ids
      @mutex.synchronize { @version_order.dup }
    end

    # Publish a new, fully built version of the book.
    #
    # The version is constructed and validated in full before it becomes
    # visible. If construction raises, the previous version remains the
    # current, complete book and nothing is added to the version history.
    #
    # @param id [ Object ] The new version identifier.
    # @param sources [ Array<Hash, String, ByteBuffer> ] The key
    #   sub-documents in original catalog order; the 1-based input index is
    #   the original row number.
    #
    # @return [ Object ] The new version identifier.
    def publish_version(id, sources)
      candidate = Version.new(id, @columns, sources)

      @mutex.synchronize do
        if @versions.key?(id)
          raise Error, "a version with id #{id.inspect} already exists"
        end

        @versions[id] = candidate
        @version_order << id
        @current = candidate
      end
      id
    end

    # The single resume entry shared by both platforms.
    #
    # With no marker, the first page of the target version is returned. With
    # a marker for the current version, reading continues after the marker's
    # read prefix. With a marker for an older version and no explicit
    # +version+, the marker's read prefix is checked against the current
    # version: if every ordered line number and protected key still matches,
    # reading continues on the current version; otherwise the first divergent
    # line is returned in a {Divergence}, leaving the marker valid for
    # resuming against its own version.
    #
    # @param page_size [ Integer ] Maximum number of rows on the page.
    # @param marker [ Marker, nil ] The page-tail marker from a previous read.
    # @param version [ Object, nil ] A specific version to read from. When
    #   given together with a marker, it must be the marker's own version.
    #
    # @return [ Page, Divergence ] The next page, or the first divergence.
    def read_page(page_size, marker: nil, version: nil)
      raise Error, 'page_size must be positive' unless page_size.is_a?(Integer) && page_size.positive?

      target, continuation = resolve_target(marker, version)

      case continuation
      when :resume
        slice_page(target, marker.read_count, marker, page_size)
      when :start
        slice_page(target, 0, nil, page_size)
      else
        check_prefix(marker, target, page_size)
      end
    end

    private

    def resolve_target(marker, version)
      @mutex.synchronize do
        if marker.nil?
          target = version ? version!(version) : require_current!
          [ target, :start ]
        elsif version
          unless version == marker.version
            raise Error,
                  "marker belongs to #{marker.version.inspect}, not #{version.inspect}"
          end
          [ version!(version), :resume ]
        elsif marker.version == @current.id
          [ @current, :resume ]
        else
          [ @current, :verify ]
        end
      end
    end

    def check_prefix(marker, target, page_size)
      marker.entries.each do |entry|
        actual = target.row_at(entry.position)
        next if actual &&
                actual.row_number == entry.row_number &&
                actual.credential == entry.credential

        return Divergence.new(marker, target.id, entry.position, entry, actual)
      end

      slice_page(target, marker.read_count, marker, page_size)
    end

    def slice_page(version, offset, marker, page_size)
      rows = version.rows[offset, page_size] || []
      Page.new(version, rows, marker)
    end

    def require_current!
      @current || raise(Error, 'no version has been published yet')
    end

    def version!(id)
      @versions.fetch(id) do
        raise Error, "unknown version #{id.inspect}"
      end
    end
  end
end
