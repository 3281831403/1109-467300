# frozen_string_literal: true

require_relative "task"
require_relative "content_fingerprint"
require_relative "content_store"

module Rake
  # A task representing a whole deliverable set that must be signed off
  # against one shared input.
  #
  # A delivery set groups several artifacts (for example a summary and an
  # original-sheet check page) that are produced from the same watched CSV
  # column projection.  The task is up to date only when the local
  # {ContentStore} holds a valid credential whose input fingerprint matches
  # the current projection and whose member digests match every current
  # artifact.  The credential is registered after the task actions finish
  # successfully; if any member fails (or a prerequisite fails), no new
  # whole-set credential is written.
  #
  # This is a plain {Task} subclass: ordinary {FileTask}s and their mtime
  # behaviour are untouched.
  #
  #   group = delivery_set "inventory" => ["out/summary.csv", "out/check.md"] do
  #     puts "both artifacts built; signing the set"
  #   end
  #   group.watches("data/现场.csv", columns: %w[票号 箱数])
  #   group.member("summary", "out/summary.csv")
  #   group.member("checkpage", "out/check.md")
  class DeliverySetTask < Task
    # Name used for the credential; defaults to the task name.
    attr_accessor :set_name

    # Shared input source path and watched named columns.
    attr_reader :input_path, :input_columns

    # Member descriptors: Array of +{ role:, path: }+.
    attr_reader :members

    # Explicit {ContentStore}; defaults to {ContentStore.default_store}.
    attr_accessor :content_store

    def initialize(task_name, app)
      super
      @set_name = task_name
      @input_path = nil
      @input_columns = []
      @members = []
    end

    # Declare the shared input table and the named columns the set is built
    # from.  Columns may be passed positionally or as +columns:+ keyword.
    def watches(source_path, columns_list = nil, columns: nil)
      columns = columns || columns_list
      @input_path = source_path.to_s
      @input_columns = Array(columns).map(&:to_s)
      self
    end

    # Declare one artifact member of the set.  +role+ is a stable label
    # (e.g. +"summary"+, +"checkpage"+).
    def member(role, path)
      @members << { role: role.to_s, path: path.to_s }
      self
    end

    # Fingerprint of the shared input projection for this run.
    def input_fingerprint
      projection.digest
    end

    # Full input descriptor persisted in the credential.
    def input_descriptor
      {
        "path" => @input_path,
        "columns" => @input_columns,
        "fingerprint" => input_fingerprint
      }
    end

    # The group is needed unless a valid whole-set credential already covers
    # the current input and every current member file.
    def needed?
      return true if @application.options.build_all
      return true if @input_path.nil? || @members.empty?

      !credential_current?
    end

    def credential_current?
      store.set_valid?(@set_name, input_fingerprint, @members)
    end

    # Run actions and register the whole-set credential on success.  A
    # failure in an action (or in a prerequisite) raises before registration.
    def execute(args = nil)
      super
      return if application.options.dryrun

      credential = store.register_set!(
        @set_name,
        input: input_descriptor,
        members: @members
      )
      store.record_run!(
        "task" => name,
        "kind" => "delivery_set",
        "status" => "ok",
        "set" => @set_name,
        "input" => input_descriptor,
        "members" => credential["members"],
        "credential" => credential["credential"]
      )
      application.trace "** Signed delivery set #{@set_name} #{credential["credential"]}" if application.options.trace
    end

    # Explicitly (re)register the credential from an action.  Useful when
    # the group task has no actions of its own but wants a readable sign-off
    # step; normally registration happens automatically in {#execute}.
    def sign_off!
      store.register_set!(@set_name, input: input_descriptor, members: @members)
    end

    def store
      @content_store || ContentStore.default_store
    end

    private

    def projection
      ContentFingerprint.for_columns(@input_path, @input_columns)
    end
  end
end
