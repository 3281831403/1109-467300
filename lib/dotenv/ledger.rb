require "set"

require "dotenv/diff"
require "dotenv/ledger/entry"
require "dotenv/ledger/sheet"
require "dotenv/ledger/version"

module Dotenv
  # A layered, trial-run configuration ledger.
  #
  # A ledger keeps a formal mapping plus any number of accepted sheets. Sheets
  # are applied in acceptance order, so a later sheet wins when two sheets
  # declare the same key. Values may reference other keys with <tt>$KEY</tt>
  # or <tt>${KEY}</tt>; references resolve against the currently effective
  # declarations, never against the parent process's ENV.
  #
  # Mutations return an immutable Version. A mutation that would introduce a
  # reference cycle is rejected as a whole: no version, sheet, or cached value
  # is changed.
  #
  # The ledger never writes to ENV. Version#mapping is the effective String
  # mapping, Version#changes is the real child-process delta, and
  # Version#child_env is the environment to hand to a collection subprocess.
  #
  #   ledger = Dotenv::Ledger.new({"HOST" => "west", "TOKEN" => "live"})
  #   ledger.accept("A", {"URL" => "$HOST"})
  #   ledger.accept("B", {"HOST" => "east"})
  #   ledger.accept("C", {"COPY" => "$URL", "TOKEN" => Dotenv::Ledger::DELETE})
  #   ledger.withdraw("B")
  #   ledger.mapping
  #   # => {"HOST"=>"west", "TOKEN"=>"live", "URL"=>"west", "COPY"=>"west"}
  class Ledger
    # Sentinel for a declaration that masks a lower layer without supplying a
    # value. A +nil+ value has the same meaning.
    DELETE = Entry::DELETE

    # Distinguishes "argument wasn't passed" from +nil+.
    UNSET = Object.new.freeze

    class Error < StandardError; end
    class InvalidSheet < Error; end
    class UnknownSheet < Error; end
    class DuplicateSheet < Error; end

    # Raised when a reference chain loops back to itself.
    class CircularReference < Error
      attr_reader :path

      def initialize(path)
        @path = path.freeze
        super("Circular reference: #{path.join(" -> ")}")
      end
    end

    Frame = Struct.new(:declarations, :values, :mapping, :sources, :deleted, :version)

    attr_reader :versions

    # @param values [Hash] the formal mapping
    # @param name [String, Symbol] source name for the formal mapping
    # @param baseline [Hash] environment inherited by the child process,
    #   defaults to the caller's current ENV
    # @param literal [Boolean] treat all formal values as literals
    def initialize(values = UNSET, **options)
      if values.equal?(UNSET)
        values = options[:formal] || options[:base] || options[:mapping] || options[:values] || {}
      end

      @formal_name = (options[:name] || options[:formal_name] || "formal").to_s.freeze
      @parent_baseline = normalize(options.key?(:baseline) ? options[:baseline] : ENV.to_h)
      @formal_entries = build_entries(@formal_name, values, literal: options.fetch(:literal, false))
      @sheets = [].freeze
      @versions = [].freeze
      @current = build_initial
    end

    # The latest committed version.
    def current
      @current.version
    end

    alias_method :version, :current

    # All committed versions, oldest first. The initial formal state is the
    # first version; every accepted, withdrawn, or replaced state adds one.
    def history
      @versions.dup
    end

    def version_at(id)
      @versions.find { |version| version.id == id }
    end

    def formal_name
      @formal_name
    end

    def formal
      @formal_entries.each_with_object({}) do |(key, entry), hash|
        hash[key] = entry.delete? ? nil : entry.raw
      end
    end

    alias_method :base, :formal

    # Sheets currently in effect, in acceptance order.
    def sheets
      @sheets.dup
    end

    def sheet_names
      @sheets.map(&:name)
    end

    def sheet(name)
      @sheets.find { |sheet| sheet.name == name.to_s }
    end

    def sheet?(name)
      !sheet(name).nil?
    end

    # Accept a sheet at the top of the stack and commit a new version.
    #
    # @overload accept(name, values, literal: false)
    # @overload accept(sheet)
    # @return [Version]
    def accept(sheet, values = UNSET, **options)
      candidate = build_sheet(sheet, values, literal: options.fetch(:literal, false))
      raise DuplicateSheet, "Sheet already accepted: #{candidate.name.inspect}" if sheet?(candidate.name)

      commit_sheets(@sheets + [candidate])
    end

    alias_method :stage, :accept

    # Accept several sheets in one ordered operation. +sheets+ may contain
    # [name, values] pairs or Sheet objects. Returns the final Version.
    def accept_all(sheets, **options)
      seen = sheet_names
      candidates = sheets.map do |item|
        candidate = item.is_a?(Sheet) ? item : build_sheet(item[0], item[1], literal: options.fetch(:literal, false))
        raise DuplicateSheet, "Sheet already accepted: #{candidate.name.inspect}" if seen.include?(candidate.name)

        seen << candidate.name
        candidate
      end
      commit_sheets(@sheets + candidates)
    end

    # Replace an accepted sheet in place, preserving its position in the
    # effective order. Only the replaced keys and their transitive dependents
    # are re-evaluated.
    def replace_sheet(name, values = UNSET, **options)
      name = name.to_s
      index = @sheets.index { |sheet| sheet.name == name }
      raise UnknownSheet, "Sheet not accepted: #{name.inspect}" if index.nil?

      candidate = build_sheet(name, values, literal: options.fetch(:literal, false))
      replacement = @sheets.dup
      replacement[index] = candidate
      commit_sheets(replacement)
    end

    alias_method :update_sheet, :replace_sheet

    # Withdraw an accepted sheet. Declarations that it shadowed become
    # effective again; if the sheet had been the only declaration for a key,
    # that key disappears from the mapping.
    def withdraw(name)
      name = name.to_s
      index = @sheets.index { |sheet| sheet.name == name }
      raise UnknownSheet, "Sheet not accepted: #{name.inspect}" if index.nil?

      replacement = @sheets.dup
      replacement.delete_at(index)
      commit_sheets(replacement)
    end

    alias_method :remove_sheet, :withdraw
    alias_method :delete, :withdraw

    # Replace the whole formal mapping. Accepted sheets remain in effect and
    # are re-applied on top of the replacement.
    def replace_formal(values = UNSET, **options)
      values = options[:values] if values.equal?(UNSET) && options.key?(:values)
      name = options.fetch(:name, @formal_name)
      entries = build_entries(name.to_s, values, literal: options.fetch(:literal, false))
      commit_formal(entries, name.to_s.freeze)
    end

    alias_method :replace_base, :replace_formal

    def formal=(values)
      replace_formal(values)
    end

    def base=(values)
      replace_formal(values)
    end

    # Commit a sheet (or a name and values) at the top of the stack.
    #
    #   ledger.commit("A", {"URL" => "$HOST"})
    #   ledger.commit(sheet)
    def commit(*args, **options)
      case args.length
      when 2
        accept(args[0], args[1], **options)
      when 1
        raise InvalidSheet, "Sheet values are required" unless args[0].is_a?(Sheet)

        accept(args[0])
      else
        raise ArgumentError, "wrong number of arguments (given #{args.length}, expected 1..2)"
      end
    end

    # Publishing helper:
    #
    #   ledger.publish("A", {"URL" => "$HOST"})   # accept a sheet
    #   ledger.publish(sheet)                    # accept a Sheet
    #   ledger.publish({"HOST" => "north"})      # replace the formal mapping
    def publish(*args, **options)
      case args.length
      when 2
        accept(args[0], args[1], **options)
      when 1
        value = args[0]
        if value.is_a?(Sheet)
          accept(value)
        elsif value.is_a?(Hash)
          replace_formal(value, **options)
        else
          accept(value, **options)
        end
      else
        raise ArgumentError, "wrong number of arguments (given #{args.length}, expected 1..2)"
      end
    end

    # Effective String mapping. Deleted keys are absent from the mapping.
    def mapping
      current.to_h
    end

    alias_method :to_h, :mapping

    def [](key)
      current[key.to_s]
    end

    def fetch(key, *args, &block)
      current.fetch(key.to_s, *args, &block)
    end

    def key?(key)
      current.key?(key.to_s)
    end

    alias_method :has_key?, :key?

    def keys
      current.keys
    end

    def each(&block)
      current.each(&block)
    end

    # Where the current value for +key+ came from: the formal mapping's name,
    # or the name of the sheet that declared it.
    def source(key)
      current.source(key.to_s)
    end

    alias_method :provenance, :source

    def sources
      current.sources
    end

    def deleted?(key)
      current.deleted?(key.to_s)
    end

    alias_method :masked?, :deleted?

    # Keys actually expanded while producing the current version.
    def evaluated_keys
      current.evaluated_keys
    end

    def evaluation_count
      current.evaluation_count
    end

    def reference?(key)
      current.reference?(key.to_s)
    end

    # The ordered set of keys that had to be resolved to produce +key+'s
    # value. Empty for literal values.
    def chain(key)
      current.chain(key.to_s)
    end

    alias_method :reference_chain, :chain

    def refs
      current.refs
    end

    def references
      current.references
    end

    # The real changes that would be handed to the child process. With no
    # argument these compare the current version against the environment the
    # child would otherwise inherit.
    def changes(baseline = UNSET)
      baseline.equal?(UNSET) ? current.changes(@parent_baseline) : current.changes(baseline)
    end

    alias_method :child_changes, :changes
    alias_method :diff, :changes

    # The value-level increment from the previous committed version.
    def previous_changes
      current.previous_changes
    end

    alias_method :changes_from_previous, :previous_changes

    # Changes between an earlier committed version and the current one.
    def changes_since(version)
      version = version_at(version) if version.is_a?(Integer)
      raise UnknownSheet, "No such version: #{version.inspect}" unless version.is_a?(Version)

      current.changes_since(version)
    end

    # A complete environment to hand to the collection subprocess. The parent
    # process's ENV is never modified. With no argument, the child's inherited
    # environment is the baseline captured when the ledger was created.
    def child_env(baseline = UNSET)
      baseline.equal?(UNSET) ? current.child_env(@parent_baseline) : current.child_env(baseline)
    end

    alias_method :subprocess_env, :child_env

    def inspect
      "#<#{self.class} revision=#{current.id.inspect} formal=#{@formal_name.inspect} " \
        "sheets=#{sheet_names.inspect} keys=#{keys.inspect}>"
    end

    private

    def normalize(hash)
      (hash || {}).transform_keys(&:to_s).dup
    end

    def build_sheet(sheet, values, literal:)
      if sheet.is_a?(Sheet)
        raise InvalidSheet, "values cannot be supplied with a Sheet" unless values.equal?(UNSET)

        return sheet
      end

      raise InvalidSheet, "Sheet values are required" if values.equal?(UNSET)

      Sheet.new(sheet.to_s, values, literal: literal)
    end

    def build_entries(name, values, literal: false)
      Sheet.new(name.to_s, values, literal: literal).entries
    end

    def build_initial
      frame = build_frame(@formal_name, @formal_entries, [])
      @versions = [frame.version].freeze
      frame
    end

    def commit_sheets(sheets)
      frame = build_frame(@formal_name, @formal_entries, sheets)
      commit_frame(frame, sheets)
      frame.version
    end

    def commit_formal(entries, name)
      frame = build_frame(name, entries, @sheets)
      commit_frame(frame, @sheets)
      @formal_entries = entries
      @formal_name = name
      frame.version
    end

    def commit_frame(frame, sheets)
      @current = frame
      @versions = (@versions + [frame.version]).freeze
      @sheets = sheets.freeze
    end

    # Build a candidate frame. Evaluation happens against local copies, so any
    # raised error simply discards the candidate.
    def build_frame(formal_name, formal_entries, sheets)
      declarations = formal_entries.dup
      sheets.each do |sheet|
        sheet.entries.each { |key, entry| declarations[key] = entry }
      end

      old = @current
      old_declarations = old ? old.declarations : {}
      values = old ? old.values.dup : {}
      chains = old ? old.version.chains : {}

      value_dirty, source_dirty = dirty_keys(old_declarations, declarations)
      dirty = expand_dependents(value_dirty, old_declarations, declarations)

      # Drop all cached values in the affected closure before resolving so a
      # dirty key can never be read back at its previous value.
      dirty.each do |key|
        values.delete(key)
        chains.delete(key)
      end

      evaluated = []
      dirty.each do |key|
        entry = declarations[key]
        next if entry.nil? || entry.delete?

        evaluate_key(key, values, declarations, [], evaluated)
        chains[key] = ReferenceChain.new(key, chain_for(key, declarations, chains, dirty, []))
      end

      source_dirty.each do |key|
        entry = declarations[key]
        if entry.nil? || entry.delete?
          chains.delete(key)
        elsif !dirty.include?(key)
          chains[key] = ReferenceChain.new(key, chain_for(key, declarations, chains, dirty, []))
        end
      end

      sources = declarations.each_with_object({}) do |(key, entry), hash|
        hash[key] = entry.source
      end

      mapping = {}
      effective = {}
      deleted = {}
      declarations.each do |key, entry|
        if entry&.delete?
          deleted[key] = true
          effective[key] = nil
        elsif entry
          value = values.fetch(key)
          mapping[key] = value
          effective[key] = value
        end
      end

      previous_mapping = old ? old.mapping : mapping

      version = Version.new(
        @versions.length + 1,
        mapping,
        sources,
        sheets.map(&:name),
        declarations.keys,
        chains: chains,
        references: declarations.select { |_key, entry| entry&.references? }.keys,
        effective_env: effective,
        deleted: deleted,
        previous_mapping: previous_mapping,
        parent_baseline: @parent_baseline,
        evaluated: evaluated
      )

      Frame.new(declarations, values, mapping, sources, deleted, version)
    end

    # Returns [value_dirty, source_dirty]. A declaration counts as a value
    # change only when its raw value, deletion status, or compiled reference
    # segments change. A provenance-only swap keeps the cached value.
    def dirty_keys(old, declarations)
      value_dirty = Set.new
      source_dirty = Set.new

      declarations.each do |key, entry|
        previous = old[key]
        if previous.nil?
          value_dirty << key
        elsif previous.delete? != entry.delete? ||
            previous.raw != entry.raw ||
            previous.segments != entry.segments
          value_dirty << key
        elsif previous.source != entry.source
          source_dirty << key
        end
      end

      (old.keys - declarations.keys).each { |key| value_dirty << key }
      [value_dirty, source_dirty]
    end

    # A changed key invalidates its own cached value and every key that can
    # reach it through a reference. Only that closure is re-evaluated.
    def expand_dependents(changed, old, declarations)
      reverse = Hash.new { |hash, key| hash[key] = [] }
      [old, declarations].each do |table|
        table.each do |key, entry|
          next if entry.nil? || entry.delete?

          entry.direct_references.each { |reference| reverse[reference] << key }
        end
      end

      dirty = Set.new
      queue = changed.to_a
      until queue.empty?
        key = queue.shift
        next if dirty.include?(key)

        dirty << key
        queue.concat(reverse[key])
      end
      dirty
    end

    def evaluate_key(key, values, declarations, stack, evaluated)
      return values[key] if values.key?(key)

      entry = declarations[key]
      return "" if entry.nil? || entry.delete?

      if stack.include?(key)
        raise CircularReference, stack[stack.index(key)..] + [key]
      end

      evaluated << key unless evaluated.include?(key)
      stack << key
      begin
        value = entry.evaluate(->(reference) { evaluate_key(reference, values, declarations, stack, evaluated) })
      ensure
        stack.pop
      end
      values[key] = value
    end

    def chain_for(key, declarations, chains, dirty, stack)
      entry = declarations[key]
      return [] if entry.nil? || entry.delete?

      stack << key
      path = []
      entry.direct_references.each do |reference|
        path << reference unless path.include?(reference)
        next if stack.include?(reference)

        nested = if dirty.include?(reference) || chains[reference].nil?
          chain_for(reference, declarations, chains, dirty, stack)
        else
          chains[reference].to_a
        end
        nested.each { |item| path << item unless path.include?(item) }
      end
      stack.pop
      path
    end
  end
end
