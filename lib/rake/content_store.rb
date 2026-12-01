# frozen_string_literal: true

require "json"
require "fileutils"
require "digest"
require "time"
require_relative "content_fingerprint"

module Rake
  # A machine-local registry for content stamps and whole-deliverable
  # credentials.
  #
  # Two kinds of records live in one small JSON file:
  #
  # * +stamps+ remember the input projection fingerprint and output digest
  #   of each {ContentFileTask} last successful run.
  # * +sets+ remember the latest signed credential for a delivery set (for
  #   example a summary plus a check page).  A credential is only written
  #   after every member artifact has been produced successfully from the
  #   same input fingerprint; the append-only +receipts+ log keeps the
  #   history of every whole-set sign-off.
  #
  # The store is intentionally a plain local file: no server, no change to
  # ordinary mtime based {FileTask}s.
  class ContentStore
    VERSION = 1

    attr_reader :path

    class << self
      # Process-wide default store used by content tasks that do not have an
      # explicit +content_store+ assigned.
      attr_accessor :default

      def default_store
        @default ||= new(ENV["RAKE_CONTENT_STORE"] ||
                         File.join(Dir.pwd, ".rake-content", "store.json"))
      end

      def reset_default!
        @default = nil
      end
    end

    def initialize(path)
      @path = File.expand_path(path)
      @mutex = Mutex.new
      @data = load_data
    end

    # Raw registry data (a deep-ish copy for inspection/evidence).
    def data
      @mutex.synchronize { JSON.parse(JSON.generate(@data)) }
    end

    # Stored stamp for a content task name, or nil.
    def stamp_for(task_name)
      @mutex.synchronize { @data["stamps"][task_name.to_s] }
    end

    # Record a successful single-artifact content run.
    def record_stamp!(task_name, stamp)
      @mutex.synchronize do
        @data["stamps"][task_name.to_s] = stringify_keys(stamp)
        persist_locked
      end
    end

    # Append a successful task execution to the local run ledger.
    def record_run!(entry)
      @mutex.synchronize do
        @data["runs"] << stringify_keys(entry).merge("at" => now_iso)
        persist_locked
      end
    end

    # Register a whole deliverable set after all members were produced.
    #
    # +input+ is a Hash with +path+, +columns+ and +fingerprint+; +members+
    # is an Array of +{role:, path:}+ descriptors.  Each existing member
    # file is digested and the signed credential over the canonical
    # manifest is returned.
    def register_set!(set_name, input:, members:)
      record = build_set_record(set_name, input: input, members: members)
      @mutex.synchronize do
        @data["sets"][set_name.to_s] = record
        @data["receipts"] << record.dup
        persist_locked
      end
      record
    end

    # Is the latest credential for +set_name+ valid for +input_fingerprint+
    # and the current member files?  Requires the recorded input fingerprint
    # to match and every member to exist with its recorded digest; the
    # credential hash itself is recomputed to detect tampering.
    def set_valid?(set_name, input_fingerprint, members)
      @mutex.synchronize do
        record = @data["sets"][set_name.to_s]
        return false unless record

        return false unless record["input"]["fingerprint"] == input_fingerprint

        current = members.map { |member| stringify_keys(member) }
        recorded_members = record["members"]
        return false unless current.size == recorded_members.size

        current.each do |member|
          recorded = recorded_members.find { |item| item["role"] == member["role"] }
          return false unless recorded
          path = member["path"]
          return false unless File.file?(path)
          return false unless ContentFingerprint.digest_file(path) == recorded["digest"]
        end

        credential_for(record) == record["credential"]
      end
    end

    # All whole-set receipts (oldest first), for audit/acceptance records.
    def receipts_for(set_name = nil)
      @mutex.synchronize do
        receipts = @data["receipts"]
        receipts = receipts.select { |receipt| receipt["set"] == set_name.to_s } if set_name
        receipts.map { |receipt| JSON.parse(JSON.generate(receipt)) }
      end
    end

    # Latest credential record for a set, or nil.
    def set_record(set_name)
      @mutex.synchronize do
        record = @data["sets"][set_name.to_s]
        record ? JSON.parse(JSON.generate(record)) : nil
      end
    end

    # Recent run ledger entries (oldest first).
    def runs
      @mutex.synchronize { @data["runs"].map { |entry| JSON.parse(JSON.generate(entry)) } }
    end

    private

    def load_data
      if File.file?(@path)
        JSON.parse(File.read(@path))
      else
        empty_data
      end
    rescue JSON::ParserError => ex
      raise "ContentStore registry #{@path} is corrupted: #{ex.message}"
    end

    def empty_data
      { "version" => VERSION, "stamps" => {}, "sets" => {}, "receipts" => [], "runs" => [] }
    end

    def build_set_record(set_name, input:, members:)
      input = stringify_keys(input)
      member_records = members.map do |member|
        member = stringify_keys(member)
        path = member["path"]
        unless File.file?(path)
          raise ArgumentError, "Cannot sign delivery set #{set_name}: member #{member["role"]} " \
                                "output #{path} does not exist"
        end
        {
          "role" => member["role"].to_s,
          "path" => path.to_s,
          "digest" => ContentFingerprint.digest_file(path),
          "bytes" => File.size(path)
        }
      end
      record = {
        "set" => set_name.to_s,
        "input" => {
          "path" => input["path"].to_s,
          "columns" => Array(input["columns"]).map(&:to_s),
          "fingerprint" => input["fingerprint"].to_s
        },
        "members" => member_records,
        "registered_at" => now_iso,
        "run_id" => input["run_id"]
      }
      record["credential"] = credential_for(record)
      record
    end

    # Deterministic credential hash over the signed manifest.
    def credential_for(record)
      buffer = +"CRED1"
      append_frame(buffer, record["set"])
      append_frame(buffer, record["input"]["path"])
      append_frame(buffer, record["input"]["columns"].join(","))
      append_frame(buffer, record["input"]["fingerprint"])
      append_uint32(buffer, record["members"].size)
      record["members"].each do |member|
        append_frame(buffer, member["role"])
        append_frame(buffer, member["path"])
        append_frame(buffer, member["digest"])
        append_uint64(buffer, member["bytes"])
      end
      "credential:sha256:#{Digest::SHA256.hexdigest(buffer.b)}"
    end

    def persist_locked
      FileUtils.mkdir_p(File.dirname(@path))
      temporary = "#{@path}.tmp-#{Process.pid}-#{Thread.current.object_id}"
      File.write(temporary, JSON.pretty_generate(@data))
      File.rename(temporary, @path)
    rescue StandardError
      File.unlink(temporary) if temporary && File.exist?(temporary)
      raise
    end

    def now_iso
      Time.now.utc.iso8601
    end

    def stringify_keys(value)
      case value
      when Hash
        value.each_with_object({}) { |(key, val), result| result[key.to_s] = stringify_keys(val) }
      when Array
        value.map { |item| stringify_keys(item) }
      else
        value
      end
    end

    def append_frame(buffer, value)
      binary = value.to_s.b
      append_uint32(buffer, binary.bytesize)
      buffer << binary
    end

    def append_uint32(buffer, value)
      buffer << [value].pack("N")
    end

    def append_uint64(buffer, value)
      buffer << [value].pack("Q>")
    end
  end
end
