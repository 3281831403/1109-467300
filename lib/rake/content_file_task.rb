# frozen_string_literal: true

require_relative "file_task"
require_relative "content_fingerprint"
require_relative "content_store"

module Rake
  # A {FileTask} with an optional content based up-to-date decision.
  #
  # Ordinary {FileTask}s decide by mtime.  A ContentFileTask instead watches
  # the named CSV columns the work order actually reads.  The projection
  # keeps the original row order and every repeated row, so a remark-only
  # edit (when the task only reads ticket number and box count) or a mere
  # mtime touch does not trigger a rebuild, while swapping box counts
  # between repeated ticket rows does.
  #
  # Declare the column contract after defining the task (the block remains
  # the normal build action):
  #
  #   sheet = content_file "out/清点汇总.csv" => ["data/现场.csv"] do |t|
  #     File.write(t.name, build_summary(t))
  #   end
  #   sheet.watch_columns("data/现场.csv", %w[票号 箱数])
  #
  # After a successful action the input fingerprint and output digest are
  # recorded in the local {ContentStore}; a failed action records nothing.
  class ContentFileTask < FileTask
    # Column contracts: an Array of +{ path:, columns: }+ hashes.
    attr_reader :content_specs

    # Optional explicit {ContentStore}; defaults to
    # {ContentStore.default_store}.
    attr_accessor :content_store

    def initialize(*args)
      super
      @content_specs = []
    end

    # Declare that this task reads +columns+ (named CSV headers) from
    # +source_path+.  Columns may be passed positionally or as +columns:+
    # keyword.  Multiple calls accumulate multiple watched sources.
    def watch_columns(source_path, columns_list = nil, columns: nil)
      columns = columns || columns_list
      @content_specs << { path: source_path.to_s, columns: Array(columns).map(&:to_s) }
      self
    end

    # Bulk setter accepting +{ source_path => [columns] }+.
    def content_columns=(mapping)
      mapping.each { |source_path, columns| watch_columns(source_path, columns) }
    end

    def content_enabled?
      !@content_specs.empty?
    end

    # Combined fingerprint over every watched projection, in declaration
    # order.
    def content_fingerprint
      parts = content_input_details.map { |detail| detail["fingerprint"] }
      combined = +"rake-content-task-v1\n"
      parts.each { |fingerprint| combined << "#{fingerprint}\n" }
      "sha256:#{Digest::SHA256.hexdigest(combined.b)}"
    end

    # Per-source projection details (columns, fingerprint, row count).
    def content_input_details
      content_specs.map do |spec|
        result = ContentFingerprint.for_columns(spec[:path], spec[:columns])
        {
          "path" => spec[:path],
          "columns" => spec[:columns],
          "fingerprint" => result.digest,
          "row_count" => result.row_count
        }
      end
    end

    # Content based up-to-date check.  Without a column contract the task
    # behaves exactly like an ordinary {FileTask}.
    def needed?
      return true if @application.options.build_all
      return super unless content_enabled?

      return true unless File.file?(name)

      current_fingerprint = content_fingerprint
      stamp = store.stamp_for(name)
      if stamp &&
         stamp["input_fingerprint"] == current_fingerprint &&
         stamp["output_digest"] == ContentFingerprint.digest_file(name)
        false
      else
        true
      end
    end

    # Run the build action(s), then persist the content stamp and run
    # ledger entry only on success.  Dry runs never record state.
    def execute(args = nil)
      super
      return if application.options.dryrun

      stamp = {
        "task" => name,
        "output" => name,
        "input_fingerprint" => content_fingerprint,
        "inputs" => content_input_details,
        "output_digest" => ContentFingerprint.digest_file(name),
        "recorded_at" => Time.now.utc.iso8601,
        "rake_version" => Rake::VERSION
      }
      store.record_stamp!(name, stamp)
      store.record_run!(
        "task" => name,
        "kind" => "content_file",
        "status" => "ok",
        "inputs" => stamp["inputs"],
        "input_fingerprint" => stamp["input_fingerprint"],
        "outputs" => [name],
        "output_digests" => { name => stamp["output_digest"] }
      )
    end

    def store
      @content_store || ContentStore.default_store
    end
  end
end
