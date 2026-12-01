# frozen_string_literal: true

require "json"

module Rover
  module Errata
    # Sparse archive of a consolidated volume.
    #
    # The manifest records the declared original type of every selected cell
    # and the full provenance of each selection (which merged window/line and
    # role selected it, in merge order). It intentionally does *not* embed a
    # copy of the shard tables: write-back always reopens the real shard cells
    # through their declared types.
    class ArchiveManifest
      FORMAT = "rover-errata-archive/1".freeze

      attr_reader :volume, :generated_at

      def initialize(volume, generated_at: Time.now)
        @volume = volume
        @generated_at = generated_at
      end

      def to_h
        {
          format: FORMAT,
          generated_at: @generated_at.iso8601,
          shards: @volume.shards.values.map { |shard| shard.to_h },
          merge_order: @volume.windows.map(&:id),
          windows: @volume.windows.map { |window| window.to_h },
          selections: @volume.occurrences.map { |occurrence| selection_hash(occurrence) }
        }
      end

      def to_json(*args)
        JSON.generate(to_h, *args)
      end

      def write_json(path)
        File.write(path, to_json)
        path
      end

      private

      def selection_hash(occurrence)
        ref = occurrence.ref
        entry = {
          sequence: occurrence.sequence,
          merge_order: occurrence.merge_order,
          window_id: occurrence.window_id,
          entry_id: occurrence.entry_id,
          role: occurrence.role,
          cell: ref.to_h
        }
        shard = @volume.shard(ref.shard)
        if shard && shard.column?(ref.column) && ref.row < shard.row_count
          reading = shard.read(ref)
          entry[:type] = reading.type
          entry[:value_state] = reading.state
          entry[:value] = json_safe(reading.raw)
        else
          entry[:type] = shard&.type_of(ref.column)
          entry[:value_state] = :unavailable
          entry[:value] = nil
        end
        entry
      end

      def json_safe(value)
        case value
        when Integer, Float, String, TrueClass, FalseClass, NilClass
          value
        else
          value.to_s
        end
      end
    end
  end
end
