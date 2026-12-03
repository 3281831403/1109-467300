# frozen_string_literal: true
# rubocop:todo all

require "json"

module BSON

  # Strict ingestion gate for legacy BSON rolls.
  #
  # A roll is a concatenation of BSON frames whose actual byte offsets and
  # lengths are given by an outer manifest. The manifest only provides the
  # outer framing: internal boundaries of a frame are discovered by parsing
  # the frame bytes themselves, and a bad frame never trusts the manifest
  # for its internal structure.
  #
  # Normal BSON decoding reads arrays in content order. The strict gate
  # decodes every frame with {BSON::StrictArrayIndex} validation enabled, so
  # arrays whose literal keys are not exactly "0", "1", "2", ... are routed
  # to the review queue as {ReviewItem} values with the offending array path,
  # the seen literal index, the expected index and the position inside the
  # original frame. Well-formed frames are returned as accepted records even
  # when an earlier frame was rejected or when frames share identical content:
  # each manifest entry is an independent incoming record.
  #
  # @example
  #   manifest = JSON.parse(File.read("manifest.json"))
  #   roll = File.binread("roll.bson")
  #   result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)
  #   result.accepted.each { |record| puts record[:id] }
  #   result.review.each { |item| puts item.message }
  module StrictIngest

    # One manifest entry resolved against a roll binary.
    Frame = Struct.new(:id, :index, :offset, :length, :kind, :bytes, :note) do
      # @return [ true, false ] whether the frame root is a BSON array
      #   (type 0x04 payload) rather than an ordinary document.
      def array_root?
        kind.to_s == "array"
      end
    end

    # A frame that failed strict array-index validation and is held for
    # manual review.
    ReviewItem = Struct.new(
      :frame_id, :frame_index, :array_path, :seen_index, :expected_index,
      :position, :element_position, :message, :error
    ) do
      # @return [ Hash ] JSON-friendly report fields.
      def to_h
        {
          frame_id: frame_id,
          frame_index: frame_index,
          array_path: array_path,
          seen_index: seen_index,
          expected_index: expected_index,
          position: position,
          element_position: element_position,
          message: message
        }
      end
    end

    # Outcome of ingesting one roll.
    Result = Struct.new(:accepted, :review, :frames) do
      # Accepted records: array of `{ id:, index:, value:, frame: }`.
      # Review items: array of {ReviewItem}.
      def accepted_count
        accepted.size
      end

      def review_count
        review.size
      end

      # @return [ true, false ] true when every frame passed the strict gate.
      def clean?
        review.empty?
      end

      # @return [ Array<String> ] ids of frames accepted in manifest order.
      def accepted_ids
        accepted.map { |record| record[:id] }
      end

      # @return [ Array<String> ] ids of frames sent to review.
      def review_ids
        review.map(&:frame_id)
      end

      # @return [ Hash ] JSON-friendly summary.
      def to_h
        {
          accepted: accepted.map { |record| { id: record[:id], index: record[:index] } },
          review: review.map(&:to_h)
        }
      end
    end

    # Decode one frame in strict array-index mode.
    #
    # @param bytes [ String ] the frame bytes (binary encoding).
    # @param kind [ String, Symbol ] "document" (default) or "array" for a
    #   frame whose root payload is an array.
    # @param options [ Hash ] extra decoder options (the strict switch is
    #   forced on).
    #
    # @return [ BSON::Document, Array ] the decoded frame value.
    def self.strict_decode(bytes, kind: "document", **options)
      buffer = BSON::ByteBuffer.new(bytes)
      decode_frame_buffer(buffer, kind, strict_options(options))
    end

    # Decode one frame with the historical content-order behavior, without
    # array-index validation. Used to compare values after repairing a frame.
    #
    # @param bytes [ String ] the frame bytes.
    # @param kind [ String, Symbol ] "document" (default) or "array".
    # @param options [ Hash ] extra decoder options.
    #
    # @return [ BSON::Document, Array ] the decoded frame value.
    def self.normal_decode(bytes, kind: "document", **options)
      buffer = BSON::ByteBuffer.new(bytes)
      decode_frame_buffer(buffer, kind, options)
    end

    # Re-encode a decoded frame value with canonical array keys. This repairs
    # a frame whose arrays used non-canonical literal indexes: decoding the
    # bad frame in normal mode reads values in content order, and serializing
    # that value writes the keys "0", "1", "2", ... again.
    #
    # @param value [ BSON::Document, Array ] a normally decoded frame value.
    #
    # @return [ String ] binary BSON frame bytes with canonical indexes.
    def self.repair(value)
      value.to_bson.to_s
    end

    # Run the strict gate over a roll and its outer manifest.
    class Gate

      # @param options [ Hash ] extra options merged into every strict decode.
      def initialize(**options)
        @options = options
      end

      # Ingest a roll binary string using a manifest hash (or JSON string).
      #
      # The manifest must describe each frame with +offset+ and +length+;
      # optional +id+ (or +name+), +index+ and +kind+ ("document" or "array")
      # are supported. Frames are sliced from the roll using the manifest;
      # all internal parsing and positions come from the frame bytes.
      #
      # @param roll_bytes [ String ] concatenated frame bytes.
      # @param manifest [ Hash, String ] manifest hash or JSON string.
      #
      # @return [ Result ] accepted records and review items.
      def ingest(roll_bytes, manifest)
        entries = manifest_entries(manifest)
        frames = build_frames(roll_bytes, entries)
        accepted = []
        review = []

        frames.each do |frame|
          begin
            value = StrictIngest.strict_decode(frame.bytes, kind: frame.kind, **@options)
          rescue Error::ArrayIndexError => error
            review << ReviewItem.new(
              frame.id,
              frame.index,
              error.array_path,
              error.seen_index,
              error.expected_index,
              error.position,
              error.element_position,
              error.message,
              error
            )
            next
          end

          accepted << { id: frame.id, index: frame.index, value: value, frame: frame }
        end

        Result.new(accepted, review, frames)
      end

      # Ingest a roll file and a manifest file from disk.
      #
      # @param roll_path [ String ] path to the concatenated roll binary.
      # @param manifest_path [ String ] path to the JSON manifest.
      #
      # @return [ Result ]
      def ingest_files(roll_path, manifest_path)
        roll_bytes = File.binread(roll_path)
        manifest = JSON.parse(File.read(manifest_path))
        ingest(roll_bytes, manifest)
      end

      private

      def manifest_entries(manifest)
        manifest = JSON.parse(manifest) if manifest.is_a?(String)
        entries = manifest["frames"] || manifest[:frames] ||
                  manifest["entries"] || manifest[:entries]
        entries.each_with_index.map do |entry, index|
          entry = entry.transform_keys(&:to_s) if entry.is_a?(Hash)
          {
            id: entry["id"] || entry["name"] || "frame-#{index + 1}",
            index: entry["index"] || index,
            offset: Integer(entry["offset"]),
            length: Integer(entry["length"]),
            kind: entry["kind"] || "document",
            note: entry["note"]
          }
        end
      end

      def build_frames(roll_bytes, entries)
        entries.map do |entry|
          bytes = roll_bytes.byteslice(entry[:offset], entry[:length])
          if bytes.nil? || bytes.bytesize != entry[:length]
            raise ArgumentError,
                  "Manifest frame #{entry[:id].inspect} at offset #{entry[:offset]} " \
                  "length #{entry[:length]} is outside the #{roll_bytes.bytesize}-byte roll"
          end
          Frame.new(entry[:id], entry[:index], entry[:offset], entry[:length],
                    entry[:kind], bytes, entry[:note])
        end
      end
    end

    def self.strict_options(options)
      options.merge(strict_array_indexes: true)
    end

    def self.decode_frame_buffer(buffer, kind, options)
      if kind.to_s == "array"
        ::Array.from_bson(buffer, **options)
      else
        BSON::Document.from_bson(buffer, **options)
      end
    end
  end
end
