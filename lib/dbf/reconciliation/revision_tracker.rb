# frozen_string_literal: true

module DBF
  module Reconciliation
    # Holds the revision graph for every warehouse manifest. Origin revisions
    # (revision 1, no replacement) apply immediately; a replacement applies
    # only once the exact old revision it names has been approved and applied.
    # Future revisions wait for the gap to fill, then the chain drains in
    # order. A revision received twice with identical content is a duplicate;
    # different content for the same revision is a conflict that waits for an
    # explicit sign-off, and manifests depending on it wait too while
    # unrelated manifests keep applying.
    #
    # State transitions are reported as events:
    #   [:apply, manifest]
    #   [:replace, old_manifest, new_manifest]
    class RevisionTracker
      def initialize
        @manifests = {}
        @candidates = Hash.new { |hash, key| hash[key] = [] }
        @applied = Set.new
        @conflicted = Set.new
        @waiters = Hash.new { |hash, key| hash[key] = Set.new }
      end

      # Registers a manifest and returns [status, blocked_by]. Every manifest
      # that becomes ready is yielded as an event, in chain order.
      def register(manifest)
        key = manifest.key

        if seen?(key, manifest)
          [:duplicate, []]
        elsif @manifests.key?(key)
          open_conflict(key, manifest)
        else
          admit(manifest) { |event| yield event }
        end
      end

      # Approves one of the conflicting candidates for a revision and returns
      # [status, blocked_by].
      def sign_off(id, revision, chosen)
        key = [id, revision]
        raise ArgumentError, "no conflict for #{id} revision #{revision}" unless @conflicted.include?(key)
        unless registered_candidate?(key, chosen)
          raise ArgumentError, 'chosen manifest is not one of the conflicting candidates'
        end

        @conflicted.delete(key)
        if @applied.include?(key)
          replace_applied(key, chosen) { |event| yield event }
        else
          @manifests[key] = chosen
          admit(chosen) { |event| yield event }
        end
      end

      def applied?(key)
        @applied.include?(key)
      end

      def manifest(key)
        @manifests[key]
      end

      def candidates(key)
        ([@manifests[key]] + @candidates[key]).compact.uniq(&:content_signature)
      end

      def conflicted?(key)
        @conflicted.include?(key)
      end

      def conflicted_keys
        @conflicted.to_a
      end

      def pending_manifests
        @manifests.values.reject { |manifest| @applied.include?(manifest.key) }
      end

      private

      def seen?(key, manifest)
        candidates(key).any? { |candidate| candidate.same_content?(manifest) }
      end

      # Sign-off approves a specific registered submission, so it matches by
      # object identity rather than content: two revisions can carry equal
      # entries while remaining different deliveries.
      def registered_candidate?(key, manifest)
        candidates(key).any? { |candidate| candidate.equal?(manifest) }
      end

      def open_conflict(key, manifest)
        @candidates[key] << manifest
        @conflicted.add(key)
        blocked = @applied.include?(key) ? [] : missing_prerequisites(@manifests[key])
        [:conflict, blocked]
      end

      def replace_applied(key, chosen)
        current = @manifests[key]
        return [:duplicate, []] if current.same_content?(chosen)

        @manifests[key] = chosen
        yield [:replace, current, chosen]
        release_waiters(key) { |event| yield event }
        [:applied, []]
      end

      def admit(manifest)
        @manifests[manifest.key] = manifest
        blocked = missing_prerequisites(manifest)
        if blocked.empty?
          apply_chain(manifest) { |event| yield event }
          [:applied, []]
        else
          park(manifest, blocked)
          # The manifest's own content is uncontested; it is pending on its
          # chain. A conflicted prerequisite is named in blocked, but only a
          # revision with competing contents itself gets :conflict.
          [:pending, blocked]
        end
      end

      # A prerequisite is usable only once applied and not itself waiting on a
      # sign-off, so a manifest depending on a conflicted revision waits too.
      def ready?(key)
        @applied.include?(key) && !@conflicted.include?(key)
      end

      def missing_prerequisites(manifest)
        return [] if manifest.origin?

        prerequisite = manifest.replaces_key
        ready?(prerequisite) ? [] : [prerequisite]
      end

      def park(manifest, blocked)
        blocked.each { |prerequisite| @waiters[prerequisite].add(manifest.key) }
      end

      def apply_chain(manifest)
        drain([manifest]) { |event| yield event }
      end

      def release_waiters(key)
        queue = []
        enqueue_waiters(key, queue)
        drain(queue) { |event| yield event }
      end

      def drain(queue)
        until queue.empty?
          current = queue.shift
          next if @applied.include?(current.key) || @conflicted.include?(current.key)

          @applied.add(current.key)
          if current.origin?
            yield [:apply, current]
          else
            yield [:replace, @manifests[current.replaces_key], current]
          end
          enqueue_waiters(current.key, queue)
        end
      end

      def enqueue_waiters(key, queue)
        @waiters[key].each do |waiter_key|
          waiter = @manifests[waiter_key]
          next unless waiter
          next if @conflicted.include?(waiter_key)
          next unless missing_prerequisites(waiter).empty?

          queue << waiter
        end
      end
    end
  end
end
