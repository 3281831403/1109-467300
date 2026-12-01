# frozen_string_literal: true

module Roo
  class Excelx
    # One <hyperlink> declaration found in a worksheet's <hyperlinks> section.
    #
    # A declaration keeps its original document position ( +index+ ) and its
    # own relationship id even when another declaration resolves to the same
    # target address. Two declarations with identical +target+ values are still
    # distinct origins/provenance.
    class HyperlinkDeclaration
      # 1-based position of the declaration inside the sheet's <hyperlinks>
      # element list, i.e. its original position.
      attr_reader :index

      attr_reader :sheet_name, :ref, :rid, :location, :display,
                  :relationship, :target, :range, :resolve_error

      def initialize(index:, ref:, rid: nil, location: nil, display: nil,
                     relationship: nil, sheet_name: nil, resolve_error: nil)
        @index = index
        @sheet_name = sheet_name
        @ref = ref.to_s
        @rid = rid
        @location = location
        @display = display
        @relationship = relationship
        @resolve_error = resolve_error
        @range = parse_range(@ref)
        @target = build_target(relationship, location)
      end

      # True when the r:id resolves to a Relationship in THIS worksheet's own
      # relationship file. Relationships are never looked up in another sheet.
      def resolved?
        !@relationship.nil? && !@target.nil?
      end

      alias valid? resolved?
      alias alive? resolved?

      # A declaration is expired/broken when its rId no longer resolves in the
      # sheet's own rels part. It is reported at its original position but never
      # participates in effective coverage.
      def broken?
        !resolved?
      end

      alias expired? broken?
      alias missing_relationship? broken?

      def href
        @target
      end

      alias url href
      alias destination target

      def covers?(row, column)
        @range&.contains?(row, column) == true
      end

      def covers_coordinate?(coordinate)
        covers?(coordinate.row, coordinate.column)
      end

      # Number of the window's cells that lie inside this declaration's raw
      # range, before later declarations override anything.
      def claimed_count_in(window)
        return 0 unless @range && window
        window.intersection_count(@range)
      end

      def to_h
        {
          index: @index,
          position: @index,
          sheet: @sheet_name,
          sheet_name: @sheet_name,
          ref: @ref,
          reference: @ref,
          range: @range&.to_h,
          rid: @rid,
          relationship_id: @rid,
          location: @location,
          display: @display,
          target: @target,
          href: @target,
          resolved: resolved?,
          valid: resolved?,
          broken: broken?,
          expired: broken?,
          resolve_error: @resolve_error
        }
      end

      def to_json(*args)
        require 'json'
        to_h.to_json(*args)
      end

      def inspect
        "#<#{self.class} index=#{@index} ref=#{@ref.inspect} " \
          "rid=#{@rid.inspect} target=#{@target.inspect} resolved=#{resolved?}>"
      end

      private

      def parse_range(reference)
        CellRange.parse(reference)
      rescue ArgumentError
        nil
      end

      def build_target(relationship, location)
        return nil unless relationship

        target = relationship['Target']
        return nil if target.nil? || target.to_s.empty?

        target = target.to_s
        target = "#{target}##{location}" if location && !location.to_s.empty?
        target
      end
    end
  end
end
