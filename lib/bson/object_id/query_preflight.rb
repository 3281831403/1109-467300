# frozen_string_literal: true
# rubocop:todo all

module BSON
  class ObjectId

    # Resolves ObjectId timestamp wrap eras from explicitly supplied evidence.
    #
    # An ObjectId keeps only the low 32 bits of its absolute Unix second. The
    # same four-byte prefix can therefore represent a different absolute
    # second in each +2**32+-second era. This preflight never infers a relation
    # between samples merely because their prefixes or trailing bytes look
    # alike: samples in different volumes are related only by an explicit
    # entry in +links+.
    #
    # The query window is half-open. Records are signed only when they fall
    # inside the window in every interpretation allowed by the evidence.
    # Records that can enter or leave with an era choice are reported as
    # pending together with the complete in/out era groups.
    #
    # @example
    #   BSON::ObjectId.query_preflight(
    #     window: [2**32 - 2, 2**32 + 2],
    #     volumes: [
    #       {
    #         name: "A",
    #         range: [-2, 2**33 + 1],
    #         samples: [
    #           { occurrence: "A-1", low: 2**32 - 2 },
    #           { occurrence: "A-2", low: 1 },
    #         ],
    #         adjacent_delta: [3, 3],
    #       },
    #     ],
    #     anchors: [
    #       { volume: "B", occurrence: "B-1", second: 2**32 + 1 },
    #     ],
    #     links: [
    #       {
    #         from: { volume: "A", occurrence: "A-2" },
    #         to: { volume: "B", occurrence: "B-1" },
    #         delta: [0, 0],
    #       },
    #     ],
    #   )
    module QueryPreflight
      # Maximum number of era choices one component may have.
      MAX_ERA_CHOICES = 4096

      # Maximum number of shifts listed individually in explanations.
      MAX_EXPLANATION_SHIFTS = 4096

      # A sample in one volume.
      Sample = Struct.new(:volume, :occurrence, :low, :oid)

      # An interval constraint on +absolute_second(to) - absolute_second(from)+.
      Edge = Struct.new(:from, :to, :lo, :hi, :kind)

      # One connected component under one relative era assignment and a set of
      # possible global shifts.
      Possibility = Struct.new(:component, :assignment, :shifts)

      # Run the preflight.
      #
      # @param [ Array<Integer, Time> ] window The half-open absolute-second
      #   window +[start, end)+.
      # @param [ Array<Hash>, Hash ] volumes The volume descriptions. A volume
      #   description requires +name+, +range+ (an inclusive absolute-second
      #   interval bounding the volume's records), and +samples+. Each sample
      #   requires +occurrence+ and +low+ (the low 32 bits). Adjacent samples
      #   are constrained by +adjacent_delta+ or, for per-pair intervals,
      #   +adjacent_deltas+.
      # @param [ Array<Hash> ] anchors Verified absolute seconds. Each anchor
      #   requires +volume+, +occurrence+, and +second+.
      # @param [ Array<Hash> ] links Explicit cross-volume relations. Each
      #   link requires +from+ and +to+ sample references and a +delta+
      #   inclusive interval for +to - from+. A same-second relation uses
      #   +[0, 0]+. A fixed permissible lag uses the lag interval.
      #
      # @return [ Result ]
      def self.call(window:, volumes:, anchors: [], links: [])
        Result.new(window, volumes, anchors, links)
      end

      # Run the preflight.
      #
      # @return [ Result ]
      def self.run(window:, volumes:, anchors: [], links: [])
        call(window: window, volumes: volumes, anchors: anchors, links: links)
      end

      # Normalize and validate the window.
      #
      # @api private
      #
      # @return [ Array<Integer> ]
      def self.normalize_window(window)
        unless window.is_a?(Array) && window.length == 2
          raise Error::InvalidObjectIdQuery, 'window must be a two-element array'
        end
        start = IndexRange.absolute_second(window[0])
        finish = IndexRange.absolute_second(window[1])
        unless finish > start
          raise Error::InvalidObjectIdQuery, 'window must be a non-empty half-open interval'
        end
        [ start, finish ]
      end

      # Merge inclusive integer intervals.
      #
      # @api private
      #
      # @return [ Array<Array<Integer>> ]
      def self.merge_ranges(ranges)
        merged = []
        ranges.sort_by(&:first).each do |range|
          if merged.empty? || range.first > merged.last.last + 1
            merged << range.dup
          else
            merged.last[1] = [ merged.last.last, range.last ].max
          end
        end
        merged
      end

      # Subtract interval lists.
      #
      # @api private
      #
      # @return [ Array<Array<Integer>> ]
      def self.subtract_ranges(left, right)
        result = left.dup
        right.each do |cut|
          next_result = []
          result.each do |range|
            if cut.last < range.first || cut.first > range.last
              next_result << range
              next
            end
            next_result << [ range.first, cut.first - 1 ] if range.first < cut.first
            next_result << [ cut.last + 1, range.last ] if range.last > cut.last
          end
          result = next_result
        end
        merge_ranges(result)
      end

      # The ceiling of an integer division.
      #
      # @api private
      #
      # @return [ Integer ]
      def self.ceil_div(numerator, denominator)
        -((-numerator).div(denominator))
      end

      # The minimum and maximum era placing a sample inside an absolute
      # second interval.
      #
      # @api private
      #
      # @return [ Array<Integer> ]
      def self.era_bounds(sample, low, high)
        [
          ceil_div(low - sample.low, IndexRange::MODULUS),
          (high - sample.low).div(IndexRange::MODULUS),
        ]
      end

      # The public result of a preflight.
      class Result
        # @return [ Array<Integer> ] The half-open window.
        attr_reader :window

        # @return [ Array<IndexRange> ] The native ObjectId index ranges.
        attr_reader :index_ranges

        # @return [ Array<Hash> ] Records inside the window in every interpretation.
        attr_reader :signed

        # @return [ Array<Hash> ] Records whose window membership depends on an era.
        attr_reader :pending

        # @return [ Hash ] Per-volume absolute-second possibilities.
        attr_reader :volume_ranges

        # @return [ Array<Hash> ] Per-component explanations.
        attr_reader :explanations

        # @return [ true, false ] Whether the evidence has any interpretation.
        attr_reader :satisfiable

        # @return [ String, nil ] Why the evidence has no interpretation.
        attr_reader :reason

        # @api private
        def initialize(window, volumes, anchors, links)
          @window = QueryPreflight.normalize_window(window)
          solver = Solver.new(@window, volumes, anchors, links)
          @satisfiable = solver.satisfiable?
          @reason = solver.reason
          @index_ranges = IndexRange.for_window(*@window)
          @signed = []
          @pending = []
          @volume_ranges = {}
          @explanations = []
          build(solver) if satisfiable
        end

        alias satisfiable? satisfiable

        # The query fragments for the native index ranges.
        #
        # @return [ Array<Hash> ]
        def index_queries
          index_ranges.map(&:to_query)
        end

        # @return [ Hash ] A serializable representation of the result.
        def to_h
          {
            window: window,
            satisfiable: satisfiable,
            reason: reason,
            signed: signed,
            pending: pending,
            volume_ranges: volume_ranges,
            explanations: explanations,
            index_ranges: index_ranges.map(&:to_h),
            index_queries: index_queries,
          }
        end

        private

        def build(solver)
          solver.samples.each { |sample| add_sample(solver, sample) }
          @volume_ranges = solver.volume_ranges
          @explanations = solver.explanations
        end

        def add_sample(solver, sample)
          valid = solver.valid_eras(sample)
          inside = solver.inside_eras(sample)
          outside = QueryPreflight.subtract_ranges(valid, inside)
          return if inside.empty?

          if outside.empty?
            signed << summary(sample, valid) if sample.oid.nil? || covered?(sample)
          else
            pending << {
              volume: sample.volume,
              occurrence: sample.occurrence,
              in_eras: inside,
              out_eras: outside,
              in_seconds: eras_to_seconds(sample, inside),
              out_seconds: eras_to_seconds(sample, outside),
            }.merge(object_id_summary(sample))
          end
        end

        def covered?(sample)
          index_ranges.any? { |range| range.cover?(sample.oid) }
        end

        def object_id_summary(sample)
          return {} unless sample.oid

          { object_id: sample.oid, object_id_covered: covered?(sample) }
        end

        def summary(sample, eras)
          seconds = eras_to_seconds(sample, eras)
          result = {
            volume: sample.volume,
            occurrence: sample.occurrence,
            low: sample.low,
            eras: eras,
            seconds: seconds,
          }
          if seconds.length == 1 && seconds.first.first == seconds.first.last
            result[:second] = seconds.first.first
          end
          result.merge(object_id_summary(sample))
        end

        def eras_to_seconds(sample, eras)
          eras.map do |range|
            [
              sample.low + range.first * IndexRange::MODULUS,
              sample.low + range.last * IndexRange::MODULUS,
            ]
          end
        end
      end

      # @api private
      class Solver
        attr_reader :samples, :reason

        def initialize(window, volumes, anchors, links)
          @window = window
          @samples = []
          @by_key = {}
          @volume_ranges_in = {}
          @anchors = {}
          @adjacency = {}
          @possibilities = []
          @reason = nil
          normalize_volumes(volumes)
          normalize_anchors(anchors)
          normalize_links(links)
          solve unless @reason
        end

        def satisfiable?
          @reason.nil?
        end

        def valid_eras(sample)
          eras = []
          possibilities_for(sample).each do |possibility|
            relative = possibility.assignment[sample]
            possibility.shifts.each { |shift| eras << [ relative + shift, relative + shift ] }
          end
          QueryPreflight.merge_ranges(eras)
        end

        def inside_eras(sample)
          eras = []
          possibilities_for(sample).each do |possibility|
            relative = possibility.assignment[sample]
            possibility.shifts.each do |shift|
              era = relative + shift
              eras << [ era, era ] if second_in_window?(sample, era)
            end
          end
          QueryPreflight.merge_ranges(eras)
        end

        def volume_ranges
          result = {}
          @possibilities.each do |possibility|
            possibility.component.each do |sample|
              relative = possibility.assignment[sample]
              possibility.shifts.each do |shift|
                second = sample.low + (relative + shift) * IndexRange::MODULUS
                current = result[sample.volume]
                result[sample.volume] = if current
                  [ [ current.first, second ].min, [ current.last, second ].max ]
                else
                  [ second, second ]
                end
              end
            end
          end
          result
        end

        def explanations
          listed = []
          @possibilities.each do |possibility|
            group = possibility.shifts
            records = possibility.component.map do |sample|
              {
                volume: sample.volume,
                occurrence: sample.occurrence,
                low: sample.low,
                era: possibility.assignment[sample],
              }
            end
            if group.length == 1
              listed << { shift: group.first, records: records.map { |record| record.merge(second: second_for(record, group.first)) } }
            elsif group.length <= MAX_EXPLANATION_SHIFTS
              group.each do |shift|
                listed << {
                  shift: shift,
                  records: records.map { |record| record.merge(second: second_for(record, shift)) },
                }
              end
            else
              listed << { shift: group, records: records }
            end
          end
          listed
        end

        private

        def possibilities_for(sample)
          @possibilities.select { |possibility| possibility.component.include?(sample) }
        end

        def second_for(record, shift)
          record[:low] + (record[:era] + shift) * IndexRange::MODULUS
        end

        def second_in_window?(sample, era)
          second = sample.low + era * IndexRange::MODULUS
          second >= @window.first && second < @window.last
        end

        def normalize_volumes(volumes)
          entries = if volumes.is_a?(Hash)
            volumes.map { |name, options| options.merge(name: name) }
          else
            volumes
          end
          unless entries.is_a?(Array)
            raise Error::InvalidObjectIdQuery, 'volumes must be an array or hash'
          end

          entries.each { |entry| normalize_volume(entry) }
        end

        def normalize_volume(entry)
          name = option(entry, :name)
          range = option(entry, :range)
          samples = option(entry, :samples)
          unless name && range.is_a?(Array) && range.length == 2 && samples.is_a?(Array)
            raise Error::InvalidObjectIdQuery, 'each volume requires name, range, and samples'
          end
          raise Error::InvalidObjectIdQuery, "duplicate volume #{name.inspect}" if @volume_ranges_in.key?(name)

          range_lo = IndexRange.absolute_second(range[0])
          range_hi = IndexRange.absolute_second(range[1])
          raise Error::InvalidObjectIdQuery, "volume #{name.inspect} has an empty range" unless range_hi >= range_lo

          @volume_ranges_in[name] = [ range_lo, range_hi ]
          delta = option(entry, :adjacent_delta)
          deltas = option(entry, :adjacent_deltas)
          samples.each_with_index do |raw, index|
            sample = build_sample(name, raw, index)
            @samples << sample
            @by_key[[ name, sample.occurrence ]] = sample
            @adjacency[sample] ||= []
            next if index.zero?

            previous = @samples[@samples.length - 2]
            interval = deltas ? deltas[index - 1] : delta
            add_edge(previous, sample, interval, :adjacent) if interval
          end
        end

        def build_sample(volume, raw, index)
          occurrence = option(raw, :occurrence)
          low = option(raw, :low)
          oid = option(raw, :object_id)
          if oid
            unless oid.is_a?(ObjectId)
              raise Error::InvalidObjectIdQuery, "sample #{index} in volume #{volume.inspect} has an invalid object_id"
            end
            low ||= oid.to_bson.to_s.unpack1('N')
          end
          unless occurrence && low.is_a?(Integer) && low >= 0 && low < IndexRange::MODULUS
            raise Error::InvalidObjectIdQuery,
                  "sample #{index} in volume #{volume.inspect} requires occurrence and a low-32 value"
          end
          Sample.new(volume, occurrence, low, oid)
        end

        def normalize_anchors(anchors)
          Array(anchors).each do |anchor|
            sample = resolve(option(anchor, :volume), option(anchor, :occurrence), 'anchor')
            second = IndexRange.absolute_second(option(anchor, :second))
            if @anchors.key?(sample) && @anchors[sample] != second
              @reason = "conflicting anchors for #{sample.volume}/#{sample.occurrence}"
              return
            end
            era = anchor_era(sample, second)
            if era.nil?
              @reason = "anchor #{sample.volume}/#{sample.occurrence} does not identify an integer era"
              return
            end
            volume_lo, volume_hi = @volume_ranges_in[sample.volume]
            unless second >= volume_lo && second <= volume_hi
              @reason = "anchor #{sample.volume}/#{sample.occurrence} is outside its volume range"
              return
            end
            @anchors[sample] = era
          end
        end

        def anchor_era(sample, second)
          numerator = second - sample.low
          return nil unless (numerator % IndexRange::MODULUS).zero?

          numerator / IndexRange::MODULUS
        end

        def normalize_links(links)
          Array(links).each do |link|
            from = resolve_ref(option(link, :from), 'link from')
            to = resolve_ref(option(link, :to), 'link to')
            add_edge(from, to, option(link, :delta), :link)
          end
        end

        def resolve_ref(ref, label)
          unless ref.is_a?(Hash)
            raise Error::InvalidObjectIdQuery, "#{label} must be a sample reference"
          end
          resolve(option(ref, :volume), option(ref, :occurrence), label)
        end

        def resolve(volume, occurrence, label)
          sample = @by_key[[ volume, occurrence ]]
          raise Error::InvalidObjectIdQuery, "unknown sample #{volume}/#{occurrence} for #{label}" unless sample

          sample
        end

        def add_edge(from, to, interval, kind)
          unless interval.is_a?(Array) && interval.length == 2
            raise Error::InvalidObjectIdQuery, "invalid #{kind} interval"
          end
          lo = IndexRange.absolute_second(interval[0])
          hi = IndexRange.absolute_second(interval[1])
          raise Error::InvalidObjectIdQuery, "empty #{kind} interval" if hi < lo

          edge = Edge.new(from, to, lo, hi, kind)
          @adjacency[from] << edge
          @adjacency[to] << edge
        end

        def option(hash, key)
          return nil unless hash.respond_to?(:key?)
          return hash[key] if hash.key?(key)

          hash[key.to_s]
        end

        def solve
          connected_components.each do |component|
            relative = relative_assignments(component)
            return if @reason

            before = @possibilities.length
            relative.each { |assignment| add_possibility(component, assignment) }
            return if @reason

            if @possibilities.length == before
              @reason = "component #{names(component)} has no consistent era assignment"
              return
            end
          end
          total = @possibilities.inject(0) { |sum, possibility| sum + possibility.shifts.length }
          if total > MAX_ERA_CHOICES
            @reason = 'the evidence leaves too many era choices'
          end
        end

        def connected_components
          seen = {}
          components = []
          @samples.each do |sample|
            next if seen[sample]

            component = []
            queue = [ sample ]
            seen[sample] = true
            until queue.empty?
              current = queue.shift
              component << current
              @adjacency[current].each do |edge|
                other = other_end(edge, current)
                next if seen[other]

                seen[other] = true
                queue << other
              end
            end
            components << component
          end
          components
        end

        def other_end(edge, sample)
          edge.from.equal?(sample) ? edge.to : edge.from
        end

        def relative_assignments(component)
          tree = spanning_tree(component)
          results = []
          assignment = { component.first => 0 }
          assign_from(results, assignment, component, tree, 1)
          if results.empty? && @reason.nil?
            @reason = "component #{names(component)} has inconsistent intervals"
          end
          results
        end

        def spanning_tree(component)
          tree = {}
          seen = { component.first => true }
          queue = [ component.first ]
          until queue.empty?
            current = queue.shift
            @adjacency[current].each do |edge|
              other = other_end(edge, current)
              next if seen[other]

              seen[other] = true
              queue << other
              tree[other] = edge
            end
          end
          tree
        end

        def assign_from(results, assignment, component, tree, index)
          return if @reason

          if index >= component.length
            results << assignment.dup
            return true
          end

          node = component[index]
          edge = tree[node]
          parent = other_end(edge, node)
          low, high = child_era_bounds(edge, parent, node, assignment[parent])
          if high < low
            return false
          end
          if high - low + 1 > MAX_ERA_CHOICES
            @reason = "component #{names(component)} has too many era choices"
            return false
          end

          found = false
          (low..high).each do |era|
            assignment[node] = era
            next unless consistent_with_assigned?(assignment, node)

            found = true if assign_from(results, assignment, component, tree, index + 1)
            break if @reason
          end
          assignment.delete(node)
          found
        end

        def child_era_bounds(edge, parent, node, parent_era)
          difference = era_difference(edge)
          if edge.from.equal?(parent)
            [ parent_era + difference[0], parent_era + difference[1] ]
          else
            [ parent_era - difference[1], parent_era - difference[0] ]
          end
        end

        def era_difference(edge)
          base = edge.to.low - edge.from.low
          [
            QueryPreflight.ceil_div(edge.lo - base, IndexRange::MODULUS),
            (edge.hi - base).div(IndexRange::MODULUS),
          ]
        end

        def consistent_with_assigned?(assignment, node)
          @adjacency[node].all? do |edge|
            other = other_end(edge, node)
            next true unless assignment.key?(other)

            difference = era_difference(edge)
            actual = assignment[edge.to] - assignment[edge.from]
            actual >= difference[0] && actual <= difference[1]
          end
        end

        def add_possibility(component, assignment)
          shifts = if @anchors.empty?
            volume_shifts(component, assignment)
          else
            anchored_shifts(component, assignment)
          end
          return if shifts.nil? || shifts.empty?

          @possibilities << Possibility.new(component, assignment, shifts)
        end

        def anchored_shifts(component, assignment)
          anchored = component.select { |sample| @anchors.key?(sample) }
          return volume_shifts(component, assignment) if anchored.empty?

          shift = @anchors[anchored.first] - assignment[anchored.first]
          return [] if anchored.any? { |sample| @anchors[sample] - assignment[sample] != shift }
          return [] unless component.all? { |sample| era_in_volume?(sample, assignment[sample] + shift) }

          [ shift ]        end

        def volume_shifts(component, assignment)
          ranges = component.map do |sample|
            volume_lo, volume_hi = @volume_ranges_in[sample.volume]
            low, high = QueryPreflight.era_bounds(sample, volume_lo, volume_hi)
            [ low - assignment[sample], high - assignment[sample] ]
          end
          low = ranges.map(&:first).max
          high = ranges.map(&:last).min
          return [] if high < low

          count = high - low + 1
          if count > MAX_ERA_CHOICES
            @reason = "component #{names(component)} has too many possible shifts"
            return []
          end
          (low..high).to_a
        end

        def era_in_volume?(sample, era)
          second = sample.low + era * IndexRange::MODULUS
          volume_lo, volume_hi = @volume_ranges_in[sample.volume]
          second >= volume_lo && second <= volume_hi
        end

        def names(component)
          component.map(&:occurrence).join(', ')
        end
      end
    end
  end
end
