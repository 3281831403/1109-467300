module Diffy
  class Compose
    # Material-level placement solver.
    #
    # Each material number is followed by its original number.  A revision
    # that puts it in a different shelf, or next to a different material, has
    # moved it.  A number absent from the base but present in a revision is
    # inserted.  Two revisions moving the same material to different places
    # produce mutually exclusive review candidates; the base placement stays
    # in the composed document.  Constraints are solved separately from the
    # line text and cycles are reported with the material numbers involved.
    class Placement
      Position = Struct.new(:id, :shelf, :before, :after, :must_precede, keyword_init: true) do
        def to_h
          {
            :id => id,
            :shelf => shelf,
            :before => before,
            :after => after,
            :must_precede => must_precede,
          }
        end
      end

      Move = Struct.new(:id, :revision, :position, keyword_init: true) do
        def to_h
          { :id => id, :revision => revision, :position => position.to_h }
        end
      end

      Insertion = Struct.new(:id, :revision, :position, keyword_init: true) do
        def to_h
          { :id => id, :revision => revision, :position => position.to_h }
        end
      end

      Deletion = Struct.new(:id, :revision, keyword_init: true) do
        def to_h
          { :id => id, :revision => revision }
        end
      end

      Conflict = Struct.new(:kind, :id, :base, :candidates, :materials, :message, keyword_init: true) do
        def to_h
          {
            :kind => kind,
            :id => id,
            :base => base,
            :candidates => candidates,
            :materials => materials,
            :message => message,
          }
        end
      end

      Result = Struct.new(
        :positions, :moves, :insertions, :deletions, :conflicts, :order,
        keyword_init: true
      ) do
        def to_h
          {
            :positions => positions,
            :moves => moves.map(&:to_h),
            :insertions => insertions.map(&:to_h),
            :deletions => deletions.map(&:to_h),
            :conflicts => conflicts.map(&:to_h),
            :order => order,
          }
        end
      end

      def initialize(base, revisions)
        @base = base
        @revisions = revisions
        @positions = {}
        @moves = []
        @insertion_proposals = []
        @deletions = []
        @conflicts = []
        @constraints = []
        @base_order = {}
        @insertion_positions = {}
        @insertion_sequence = {}
        @conflicted_moves = []
      end

      def call
        seed_base
        @revisions.each { |label, document| collect_revision(label, document) }
        apply_moves
        apply_deletions
        apply_insertions
        build_constraints
        resolve_order
        Result.new(
          :positions => @positions,
          :moves => @moves,
          :insertions => @insertion_proposals,
          :deletions => @deletions,
          :conflicts => @conflicts,
          :order => @order,
        )
      end

      private

      def seed_base
        @base.items.each do |id, spec|
          next if spec.deleted?

          @positions[id] = position_of(spec)
        end
        @base.order.each_with_index do |id, index|
          @base_order[id] = index
        end
      end

      def collect_revision(label, document)
        document.items.each do |id, spec|
          base_spec = @base.item(id)
          if base_spec
            if spec.deleted?
              @deletions << Deletion.new(:id => id, :revision => label)
            else
              record_move(label, id, spec, base_spec)
            end
          elsif !spec.deleted?
            @insertion_proposals << Insertion.new(
              :id => id,
              :revision => label,
              :position => position_of(spec),
            )
          end
        end
      end

      def position_of(spec, base_spec = nil)
        base_spec ||= @base.item(spec.id)
        Position.new(
          :id => spec.id,
          :shelf => spec.shelf || (base_spec && base_spec.shelf),
          :before => spec.before,
          :after => spec.after,
          :must_precede => spec.must_precede,
        )
      end

      def record_move(label, id, spec, base_spec)
        destination = position_of(spec, base_spec)
        return if same_placement?(base_spec, destination)

        existing = @moves.select { |move| move.id == id }
        proposals = existing.map(&:to_h) + [Move.new(:id => id, :revision => label, :position => destination).to_h]
        if proposals.map { |proposal| anchor_key(Position.new(**proposal[:position])) }.uniq.length > 1
          register_conflict(
            :move,
            id,
            position_of(base_spec).to_h,
            proposals,
            [id],
            "Material #{id.inspect} is moved to different destinations; " \
            "both destinations are kept for review and the base placement stays in the draft",
          )
          @conflicted_moves << id
          @moves << Move.new(:id => id, :revision => label, :position => destination)
          return
        end

        @moves << Move.new(:id => id, :revision => label, :position => destination)
      end

      def apply_moves
        moved_ids = @moves.map(&:id).uniq
        moved_ids.each do |id|
          next if @conflicted_moves.include?(id)

          move = @moves.reverse.find { |candidate| candidate.id == id }
          @positions[id] = move.position
        end
      end

      def apply_deletions
        grouped = @deletions.group_by(&:id)
        grouped.each do |id, deletions|
          if deletions.length == @revisions.length
            @positions.delete(id)
          else
            labels = deletions.map(&:revision)
            register_conflict(
              :deletion,
              id,
              @base.item(id) && position_of(@base.item(id)).to_h,
              deletions.map(&:to_h),
              [id],
              "Material #{id.inspect} is deleted by #{labels.map(&:inspect).join(', ')} " \
              "but kept by the other list; the base placement stays in the draft",
            )
          end
        end
      end

      def apply_insertions
        grouped = @insertion_proposals.group_by(&:id)
        grouped.each do |id, insertions|
          keys = insertions.map { |insertion| anchor_key(insertion.position) }.uniq
          next if keys.length == 1

          register_conflict(
            :insertion,
            id,
            nil,
            insertions.map(&:to_h),
            [id, insertions.first.position.before].compact,
            "Material #{id.inspect} is inserted at different anchors; " \
            "the candidates are kept for review",
          )
        end

        accepted = @insertion_proposals.reject do |insertion|
          @conflicts.any? { |conflict| conflict.kind == :insertion && conflict.id == insertion.id }
        end
        accepted.each do |insertion|
          @positions[insertion.id] ||= insertion.position
          @insertion_positions[insertion.id] ||= insertion.position
          @insertion_sequence[insertion.id] ||= @insertion_sequence.length
        end
      end

      def anchor_key(position)
        [position.shelf, position.before, position.after]
      end

      def anchor_key(position)
        [position.shelf, position.before, position.after]
      end

      def same_placement?(base_spec, revision_spec)
        return false unless base_spec.before == revision_spec.before
        return false unless base_spec.after == revision_spec.after
        return false unless base_spec.must_precede == revision_spec.must_precede
        return true if revision_spec.shelf.nil?

        base_spec.shelf == revision_spec.shelf
      end

      def build_constraints
        @positions.each do |id, position|
          @constraints << [id, position.before, :before] if position.before
          @constraints << [position.after, id, :after] if position.after
          @constraints << [id, position.must_precede, :must_precede] if position.must_precede
        end

        @insertion_proposals.each do |insertion|
          position = insertion.position
          @constraints << [insertion.id, position.before, :insertion_before] if position.before
          @constraints << [position.after, insertion.id, :insertion_after] if position.after
          if position.must_precede
            @constraints << [insertion.id, position.must_precede, :insertion_must_precede]
          end
        end

        @base.precedes.each do |from, targets|
          Array(targets).each { |to| @constraints << [from, to, :document] }
        end

        @constraints = @constraints.uniq
        known = @positions.keys + @insertion_proposals.map(&:id)
        @constraints.each do |from, to, kind|
          unless known.include?(from)
            raise ArgumentError, "Constraint #{from.inspect} -> #{to.inspect} (#{kind}) " \
                                 "names unknown material #{from.inspect}"
          end
          unless known.include?(to)
            raise ArgumentError, "Constraint #{from.inspect} -> #{to.inspect} (#{kind}) " \
                                 "names unknown material #{to.inspect}"
          end
          if from == to
            register_conflict(
              :cycle,
              from,
              nil,
              [{ :from => from, :to => to, :kind => kind }],
              [from],
              "Material #{from.inspect} is constrained to precede itself",
            )
          end
        end
      end

      def resolve_order
        nodes = (@positions.keys + @insertion_proposals.map(&:id)).uniq
        graph = {}
        nodes.each { |id| graph[id] = [] }
        @constraints.each do |from, to, _kind|
          next if from == to

          graph[from] << to unless graph[from].include?(to)
        end

        cycles = find_cycles(graph)
        if cycles.any?
          break_cycle_edges(graph, cycles)
          cycles.each do |cycle|
            materials = cycle.uniq
            register_conflict(
              :cycle,
              nil,
              nil,
              @broken_edges.select { |from, to| materials.include?(from) || materials.include?(to) }
                .map { |from, to| { :from => from, :to => to, :kind => :broken } },
              materials,
              "Placement constraints form a cycle involving #{materials.map(&:inspect).join(', ')}; " \
              "the cycle edges were broken only to lay out a draft",
            )
          end
        end

        @order = priority_topological_order(nodes, graph, cycles)
      end

      def break_cycle_edges(graph, cycles)
        broken = []
        cycles.each do |cycle|
          nodes = cycle.uniq
          ranks = nodes.sort_by { |id| priority_key(id, nodes) }
          nodes.each do |from|
            graph[from].select { |to| nodes.include?(to) }.each do |to|
              next if ranks.index(from) < ranks.index(to)

              graph[from].delete(to)
              broken << [from, to]
            end
          end
        end
        @broken_edges = broken
      end

      # Stable topological order.  A "before X" insertion gets a key just
      # below X and an "after X" insertion just above X, so constraints on the
      # registered material decide order and unrelated items keep their base
      # document order.
      def priority_topological_order(nodes, graph, cycles = [])
        cyclic = cycles.flat_map { |cycle| cycle.uniq }.uniq
        indegree = Hash.new(0)
        nodes.each { |id| indegree[id] = 0 }
        graph.each do |_from, children|
          children.each { |to| indegree[to] += 1 }
        end

        ready = nodes.select { |id| indegree[id].zero? }
        order = []
        until ready.empty?
          node = ready.min_by { |id| priority_key(id, cyclic) }
          ready.delete(node)
          order << node
          graph[node].each do |child|
            indegree[child] -= 1
            ready << child if indegree[child].zero?
          end
        end

        remaining = (nodes - order).sort_by { |id| priority_key(id, cyclic) }
        order.concat(remaining)
        order
      end

      def priority_key(id, cyclic = [])
        position = @positions[id] || @insertion_positions[id]
        insertion_sequence = @insertion_sequence[id]
        junction = cyclic.include?(id) ? -1 : 0

        if position && position.before && @base_order.key?(position.before)
          index = @base_order[position.before]
          [index, junction, -1, insertion_sequence || 0, id]
        elsif position && position.after && @base_order.key?(position.after)
          index = @base_order[position.after]
          [index, junction, 1, insertion_sequence || 0, id]
        elsif @base_order.key?(id)
          [@base_order[id], junction, 0, 0, id]
        else
          [@base_order.length, junction, 0, insertion_sequence || 0, id]
        end
      end

      def find_cycles(graph)
        state = {}
        stack = []
        found = []

        visit = lambda do |node|
          if state[node] == :active
            index = stack.index(node)
            found << (stack[index..] + [node])
            return
          end
          return if state[node] == :done

          state[node] = :active
          stack.push(node)
          graph[node].each { |child| visit.call(child) }
          stack.pop
          state[node] = :done
        end

        graph.keys.each { |node| visit.call(node) }
        found.uniq
      end

      def register_conflict(kind, id, base, candidates, materials, message)
        @conflicts << Conflict.new(
          :kind => kind,
          :id => id,
          :base => base,
          :candidates => candidates,
          :materials => materials.compact.uniq,
          :message => message,
        )
      end
    end
  end
end
