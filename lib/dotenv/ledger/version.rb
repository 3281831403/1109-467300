module Dotenv
  class Ledger
    # A committed view of a ledger. Versions are immutable: a failed publish
    # leaves the previous version untouched and a successful one is a new
    # snapshot.
    class Version
      # Hash-like environment destined for a child process. It compares as a
      # Hash and also destructures as [env, changes].
      class ChildEnvironment < Hash
        attr_reader :changes

        def initialize(environment, changes)
          super()
          merge!(environment)
          @changes = changes.freeze
        end

        def env
          self
        end

        def to_ary
          [self, @changes]
        end

        def with_changes
          [self, @changes]
        end
      end

      attr_reader :id, :sheets, :order, :parent_baseline

      def initialize(id, mapping, sources, sheets, order, chains:, references:, effective_env:,
        deleted:, previous_mapping:, parent_baseline: {}, evaluated: [])
        @id = id
        @mapping = mapping.freeze
        @sources = sources.freeze
        @sheets = sheets.freeze
        @order = order.freeze
        @chains = chains.freeze
        @references = references.freeze
        @effective_env = effective_env.freeze
        @deleted = deleted.freeze
        @previous_mapping = previous_mapping.freeze
        @parent_baseline = parent_baseline.freeze
        @evaluated = evaluated.freeze
        freeze
      end

      # Effective String mapping. Deleted keys are absent.
      def mapping
        @mapping
      end

      def [](key)
        @mapping[key]
      end

      def fetch(key, *args, &block)
        @mapping.fetch(key, *args, &block)
      end

      def key?(key)
        @mapping.key?(key)
      end

      alias_method :include?, :key?
      alias_method :has_key?, :key?

      def to_h
        @mapping.dup
      end

      def source(key)
        @sources[key.to_s]
      end

      alias_method :origin, :source

      def sources
        @sources.dup
      end

      def deleted?(key)
        @deleted[key.to_s]
      end

      alias_method :masked?, :deleted?

      # Keys whose references were actually expanded while producing this
      # version. Keys whose cached values were reused do not appear.
      def evaluated_keys
        @evaluated.dup
      end

      def evaluation_count
        @evaluated.length
      end

      def keys
        @mapping.keys
      end

      def each(&block)
        @mapping.each(&block)
      end

      # The ordered set of keys that had to be resolved to produce +key+'s
      # value.
      def chain(key)
        @chains.fetch(key.to_s) { ReferenceChain.new(key.to_s, []) }
      end

      alias_method :reference_chain, :chain

      def chains
        @chains.dup
      end

      # Apply this version to a child process environment. Returns a copy of
      # the baseline with changed values applied and deleted keys removed, plus
      # the effective changes that would actually be handed to the child.
      #
      # @param baseline [Hash] environment inherited by the child
      # @return [ChildEnvironment]
      def child_env(baseline = @parent_baseline)
        base = normalize(baseline)
        updated = target(base)
        ChildEnvironment.new(updated, Dotenv::Diff.new(a: base, b: updated).env)
      end

      alias_method :child_environment, :child_env

      # The real changes that turn +baseline+ into this version and would be
      # handed to the child process. Keys not declared by the ledger are not
      # expanded.
      def changes(baseline = @parent_baseline)
        base = normalize(baseline)
        Dotenv::Diff.new(a: base, b: target(base)).env
      end

      alias_method :child_changes, :changes

      # The value-level delta from +version+ (an earlier committed Version) to
      # this one. Removed values map to nil.
      def changes_since(version)
        Dotenv::Diff.new(a: version.mapping, b: @mapping).env
      end

      alias_method :diff_from, :changes_since

      # The increment from the immediately previous committed version.
      def previous_changes
        Dotenv::Diff.new(a: @previous_mapping, b: @mapping).env
      end

      alias_method :changes_from_previous, :previous_changes

      def reference?(key)
        @references.include?(key.to_s)
      end

      def references
        @references.dup
      end

      def refs
        @chains.each_with_object({}) do |(key, chain), hash|
          hash[key] = chain.to_a
        end
      end

      def inspect
        "#<#{self.class} id=#{@id.inspect} keys=#{@mapping.keys.inspect}>"
      end

      private

      def normalize(hash)
        (hash || {}).transform_keys(&:to_s).dup
      end

      def target(base)
        updated = base.dup
        @effective_env.each do |key, value|
          if value.nil?
            updated.delete(key)
          else
            updated[key] = value
          end
        end
        updated
      end
    end

    # The reference chain for one key in a committed version.
    class ReferenceChain
      include Enumerable

      attr_reader :key, :path

      def initialize(key, path)
        @key = key
        @path = path.freeze
        freeze
      end

      def empty?
        @path.empty?
      end

      def each(&block)
        @path.each(&block)
      end

      alias_method :to_a, :path

      def inspect
        "#<#{self.class} key=#{@key.inspect} #{@path.inspect}>"
      end
    end
  end
end
