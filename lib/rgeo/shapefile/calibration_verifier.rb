# frozen_string_literal: true

module RGeo
  module Shapefile
    # A single approved calibration: a named coordinate transform that maps a
    # source point onto the coordinate frame of the control points.
    #
    # The transform is given as a block receiving +x+, +y+ and returning the
    # transformed pair +[x, y]+. Calibrations are pure functions of the
    # coordinates; the manual's allowed operations (axis ordering, axis
    # direction, whole-grid translation) are all expressible this way.
    class Calibration
      attr_reader :name

      def initialize(name_, &block_)
        raise ArgumentError, "Calibration requires a transform block" unless block_

        @name = name_
        @transform = block_
      end

      def apply(x_, y_)
        @transform.call(x_, y_)
      end
    end

    # One sampled point occurrence.
    #
    # Every point is identified by the Shapefile record number it came from
    # together with its position inside that MultiPoint. Two samples that
    # share the same coordinates are still distinct occurrences when their
    # record/position identities differ, and must never be collapsed.
    class Occurrence < Struct.new(:record, :position, :x, :y, keyword_init: true)
      # Build an occurrence from an RGeo point (anything responding to #x/#y)
      # or a plain +[x, y]+ pair.
      def self.from(point_, record:, position:)
        x_, y_ = point_.respond_to?(:x) ? [point_.x, point_.y] : point_
        new(record: record, position: position, x: x_, y: y_)
      end

      def key
        [record, position]
      end
    end

    # A correspondence between one source occurrence and one control
    # occurrence, scoped to a group.
    class Pairing < Struct.new(:group, :source, :control, keyword_init: true)
    end

    # A complete explanation of the batch: one calibration shared by every
    # group plus a full correspondence for each group.
    class Solution < Struct.new(:calibration_name, :pairings, keyword_init: true)
    end

    # Describes why a calibration cannot explain a group, naming the concrete
    # original record numbers involved instead of relying on table order.
    class Blocker < Struct.new(:calibration_name, :group, :reason, :detail,
                               :source, :control, :known_pairing, keyword_init: true)
    end

    # Cross-checks the source MultiPoints of a calibration batch against the
    # control MultiPoints.
    #
    # The verifier never mutates the originals: it works from the occurrences
    # read in the normal MultiPoint order. For every candidate calibration it
    # decides whether each group admits a one-to-one correspondence in which
    # every transformed source lands on a control within the group tolerance.
    # A control record number may be used at most once per group, so two
    # points that merely share a control record number cannot both be placed.
    # The same calibration must explain every group.
    class CalibrationVerifier
      # Hard safety bound on the matchings retained for one group/calibration.
      MATCHING_CAP = 10_000

      # +groups+ maps a group key to:
      #   { sources: [Occurrence], controls: [Occurrence], tolerance: Numeric }
      # +known_relations+ is an array of Pairing that have already been
      # verified and must be honoured. +solution_limit+ caps how many complete
      # (calibration, correspondence) explanations are returned.
      def initialize(groups_, calibrations_, known_relations: [], solution_limit: 2)
        @groups = groups_
        @calibrations = calibrations_
        @known = known_relations
        @limit = solution_limit
        @group_results = {}
        _validate!
      end

      # Build occurrences from an RGeo MultiPoint, keeping the original point
      # order. +record_numbers+ is either one record number applying to every
      # point or an array giving the original record number of each position.
      def self.occurrences_from_multipoint(multipoint_, record_numbers:)
        count_ = multipoint_.num_geometries
        numbers_ =
          if record_numbers.is_a?(Array)
            record_numbers
          else
            Array.new(count_, record_numbers)
          end
        unless numbers_.length == count_
          raise ArgumentError, "record_numbers count does not match the MultiPoint size"
        end

        multipoint_.each_with_index.map do |point_, index_|
          Occurrence.new(
            record: numbers_[index_],
            position: index_,
            x: point_.x,
            y: point_.y
          )
        end
      end

      def verify
        @calibrations.each do |calibration_|
          @group_results[calibration_.name] = {}
          @groups.each do |group_, data_|
            @group_results[calibration_.name][group_] = _evaluate_group(group_, data_, calibration_)
          end
        end

        common_names_ = @calibrations.map(&:name).select do |name_|
          @groups.keys.all? { |group_| @group_results[name_][group_][:compatible] }
        end

        if common_names_.empty?
          Report.new(solvable: false, common_calibration_names: [], confirmed_pairings: [],
                     solutions: [], blockers: _blockers)
        else
          Report.new(
            solvable: true,
            common_calibration_names: common_names_,
            confirmed_pairings: _confirmed_pairings(common_names_),
            solutions: _build_solutions(common_names_),
            blockers: []
          )
        end
      end

      private

      def _validate!
        raise ArgumentError, "groups must be a non-empty Hash" unless @groups.is_a?(Hash) && !@groups.empty?
        raise ArgumentError, "at least one calibration is required" if @calibrations.empty?

        @calibrations.each do |calibration_|
          unless calibration_.is_a?(Calibration)
            raise ArgumentError, "calibrations must be Calibration objects"
          end
        end

        @groups.each do |group_, data_|
          sources_ = data_[:sources]
          controls_ = data_[:controls]
          unless sources_.is_a?(Array) && controls_.is_a?(Array) && !sources_.empty? && !controls_.empty?
            raise ArgumentError, "group #{group_.inspect} needs non-empty sources and controls"
          end
          unless sources_.length == controls_.length
            raise ArgumentError, "group #{group_.inspect} has unequal source/control counts"
          end
          unless data_[:tolerance].is_a?(Numeric)
            raise ArgumentError, "group #{group_.inspect} needs a numeric tolerance"
          end
          _unique_keys!(group_, sources_, "source")
          _unique_keys!(group_, controls_, "control")
        end

        @known.each do |pairing_|
          data_ = @groups[pairing_.group]
          raise ArgumentError, "known relation references unknown group #{pairing_.group.inspect}" unless data_
          unless data_[:sources].any? { |occurrence_| occurrence_.key == pairing_.source.key }
            raise ArgumentError, "known relation source #{pairing_.source.key} is not in group #{pairing_.group.inspect}"
          end
          unless data_[:controls].any? { |occurrence_| occurrence_.key == pairing_.control.key }
            raise ArgumentError, "known relation control #{pairing_.control.key} is not in group #{pairing_.group.inspect}"
          end
        end
      end

      def _unique_keys!(group_, occurrences_, side_)
        keys_ = occurrences_.map(&:key)
        return if keys_.uniq.length == keys_.length

        raise ArgumentError, "duplicate #{side_} record/position in group #{group_.inspect}"
      end

      def _evaluate_group(group_, data_, calibration_)
        sources_ = data_[:sources]
        controls_ = data_[:controls]
        tolerance_ = data_[:tolerance]
        fixed_ = _fixed_for(group_)

        candidates_ = {}
        sources_.each do |source_|
          transformed_x_, transformed_y_ = calibration_.apply(source_.x, source_.y)
          candidates_[source_.key] = controls_.select do |control_|
            _within?(transformed_x_, transformed_y_, control_, tolerance_)
          end
        end

        fixed_.each do |source_key_, control_|
          unless candidates_[source_key_].any? { |candidate_| candidate_.key == control_.key }
            return _incompatible(
              calibration_, group_, :known_relation_violated,
              "verified relation cannot be reproduced by the calibration",
              known_pairing: _pairing_for(group_, source_key_, control_.key),
              control: control_
            )
          end
        end

        fixed_records_ = fixed_.values.map(&:record)
        if fixed_records_.uniq.length != fixed_records_.length
          return _incompatible(
            calibration_, group_, :known_relation_conflict,
            "verified relations claim the same control record number",
            known_pairing: fixed_.map { |source_key_, control_| _pairing_for(group_, source_key_, control_.key) }.first
          )
        end

        matchings_ = _matchings(sources_, candidates_, fixed_)
        if matchings_.empty?
          _no_matching_blocker(calibration_, group_, sources_, candidates_, fixed_)
        else
          { compatible: true, matchings: matchings_, blocker: nil }
        end
      end

      def _within?(transformed_x_, transformed_y_, control_, tolerance_)
        (transformed_x_ - control_.x).abs <= tolerance_ &&
          (transformed_y_ - control_.y).abs <= tolerance_
      end

      def _fixed_for(group_)
        result_ = {}
        @known.each do |pairing_|
          result_[pairing_.source.key] = pairing_.control if pairing_.group == group_
        end
        result_
      end

      # Enumerate one-to-one matchings. A control record number can be used at
      # most once, so distinct positions that happen to share a record number
      # compete for the same slot.
      def _matchings(sources_, candidates_, fixed_)
        @dead_end_key = nil
        assignment_ = {}
        used_records_ = {}

        fixed_.each do |source_key_, control_|
          return [] unless candidates_[source_key_].any? { |candidate_| candidate_.key == control_.key }
          return [] if used_records_.key?(control_.record)

          used_records_[control_.record] = source_key_
          assignment_[source_key_] = control_
        end

        remaining_ = sources_.reject { |source_| assignment_.key?(source_.key) }
        results_ = []
        _backtrack(remaining_, candidates_, assignment_, used_records_, results_)
        results_
      end

      def _backtrack(remaining_, candidates_, assignment_, used_records_, results_)
        return if results_.size >= MATCHING_CAP
        if remaining_.empty?
          results_ << assignment_.dup
          return
        end

        chosen_ = remaining_.min_by do |source_|
          candidates_[source_.key].count { |control_| !used_records_.key?(control_.record) }
        end
        feasible_ = candidates_[chosen_.key].reject { |control_| used_records_.key?(control_.record) }
        if feasible_.empty?
          @dead_end_key = chosen_.key
          return
        end

        rest_ = remaining_ - [chosen_]
        feasible_.each do |control_|
          assignment_[chosen_.key] = control_
          used_records_[control_.record] = chosen_.key
          _backtrack(rest_, candidates_, assignment_, used_records_, results_)
          used_records_.delete(control_.record)
          assignment_.delete(chosen_.key)
          break if results_.size >= MATCHING_CAP
        end
      end

      def _no_matching_blocker(calibration_, group_, sources_, candidates_, fixed_)
        used_records_ = fixed_.values.each_with_object({}) do |control_, hash_|
          hash_[control_.record] = control_
        end

        stranded_ = sources_.reject { |source_| fixed_.key?(source_.key) }.find do |source_|
          candidates_[source_.key].none? { |control_| !used_records_.key?(control_.record) }
        end

        if stranded_
          occupied_ = candidates_[stranded_.key].map(&:record).uniq
          holding_ = fixed_.find { |_, control_| occupied_.include?(control_.record) }
          known_pairing_ =
            if holding_
              _pairing_for(group_, holding_[0], holding_[1].key)
            end
          detail_ =
            "source record #{stranded_.record} position #{stranded_.position} can only use control " \
              "record #{occupied_.join('/')}, already taken by a verified relation"
          return _incompatible(
            calibration_, group_, :control_record_exhausted, detail_,
            source: stranded_, known_pairing: known_pairing_
          )
        end

        dead_end_ = sources_.find { |source_| source_.key == @dead_end_key }
        detail_ =
          if dead_end_
            "no one-to-one placement remains for source record #{dead_end_.record} position #{dead_end_.position}"
          else
            "sources and controls cannot be put in one-to-one correspondence"
          end
        _incompatible(calibration_, group_, :no_bijection, detail_, source: dead_end_)
      end

      def _incompatible(calibration_, group_, reason_, detail_, source: nil, control: nil, known_pairing: nil)
        {
          compatible: false,
          matchings: [],
          blocker: Blocker.new(
            calibration_name: calibration_.name,
            group: group_,
            reason: reason_,
            detail: detail_,
            source: source,
            control: control,
            known_pairing: known_pairing
          )
        }
      end

      def _pairing_for(group_, source_key_, control_key_)
        source_ = @groups[group_][:sources].find { |occurrence_| occurrence_.key == source_key_ }
        control_ = @groups[group_][:controls].find { |occurrence_| occurrence_.key == control_key_ }
        Pairing.new(group: group_, source: source_, control: control_)
      end

      def _blockers
        @calibrations.flat_map do |calibration_|
          @groups.keys.map do |group_|
            result_ = @group_results[calibration_.name][group_]
            result_[:blocker] unless result_[:compatible]
          end.compact
        end
      end

      def _confirmed_pairings(common_names_)
        confirmed_ = []
        @groups.each do |group_, data_|
          data_[:sources].each do |source_|
            controls_ = common_names_.flat_map do |name_|
              @group_results[name_][group_][:matchings].map { |matching_| matching_[source_.key] }
            end
            unique_ = controls_.uniq(&:key)
            confirmed_ << Pairing.new(group: group_, source: source_, control: unique_.first) if unique_.length == 1
          end
        end
        confirmed_
      end

      def _build_solutions(common_names_)
        solutions_ = []
        common_names_.each do |calibration_name_|
          group_keys_ = @groups.keys
          options_ = group_keys_.map { |group_| @group_results[calibration_name_][group_][:matchings] }
          combinations_ = options_.first.product(*options_[1..])
          combinations_.each do |combination_|
            break if solutions_.size >= @limit

            pairings_ = {}
            group_keys_.each_with_index do |group_, index_|
              pairings_[group_] = _to_pairings(group_, combination_[index_])
            end
            solutions_ << Solution.new(calibration_name: calibration_name_, pairings: pairings_)
          end
          break if solutions_.size >= @limit
        end
        solutions_
      end

      def _to_pairings(group_, matching_)
        matching_.map do |source_key_, control_|
          _pairing_for(group_, source_key_, control_.key)
        end.sort_by { |pairing_| pairing_.source.position }
      end

      # The outcome of a batch cross-check.
      class Report
        attr_reader :common_calibration_names, :confirmed_pairings, :solutions, :blockers

        def initialize(solvable:, common_calibration_names:, confirmed_pairings:, solutions:, blockers:)
          @solvable = solvable
          @common_calibration_names = common_calibration_names
          @confirmed_pairings = confirmed_pairings
          @solutions = solutions
          @blockers = blockers
        end

        def solvable?
          @solvable
        end
      end
    end
  end
end
