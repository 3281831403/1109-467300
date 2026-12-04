require "set"

module MARC
  # MARC::TransferAudit reconstructs the physical movement history of the
  # individual copies (volumes) of one title from an ordered batch of
  # transfer records, using only evidence present in the original MARC.
  #
  # Background of the problem it solves:
  #
  # * an 852 (shelving location) and an 876 (item holding) inside one
  #   record are paired by their $8 link number;
  # * after a copy is sent to another library it may be re-numbered there,
  #   so an 852/876 $8 can legitimately end up attached to a different
  #   physical copy than the one that originally carried it;
  # * one barcode may be stuck on two physical copies, and a transfer slip
  #   may only name a barcode plus the allowed original-field provenances;
  # * only part of the physical copy number may be known on a slip.
  #
  # Hard rules enforced when a trajectory is built:
  #
  # * a transfer moves exactly one physical copy;
  # * that copy must actually be at the sending library at that moment;
  # * receiving a copy never creates an additional copy;
  # * the next transfer may immediately move the copy just received.
  #
  # A link number is provenance evidence, not an identity. It is never
  # used to invent a missing copy, and a link number that only exists on
  # another record is reported as an orphan instead of filling a gap.
  class TransferAudit
    # A physical copy of the title known at file open.
    Copy = Struct.new(:id, :origin_library, :origin_copy_number, :barcodes, :origins)

    # One transfer event in the order in which it happened.
    Event = Struct.new(:seq, :from, :to, :barcode, :allowed_origins,
      :copy_number, :partial, :links)

    # One assigned move inside a full trajectory.
    Move = Struct.new(:seq, :copy_id, :from, :to, :renumbered_links)

    # One complete explanation of every event in sequence.
    Trajectory = Struct.new(:moves) do
      # Final library of every copy after all moves.
      def final_locations(copies)
        locations = {}
        copies.each_value { |copy| locations[copy.id] = copy.origin_library }
        moves.each { |move| locations[move.copy_id] = move.to }
        locations
      end

      # The location history of one copy, starting with the opening state.
      def copy_trace(copy_id, copies)
        trace = [[:opening, copies[copy_id].origin_library]]
        moves.each do |move|
          next unless move.copy_id == copy_id
          trace << [move.seq, move.from + "->" + move.to]
        end
        trace
      end
    end

    # A dead end reached while explaining an event.
    Conflict = Struct.new(:event_seq, :reasons, :blocked_by)

    # A link number observed only on transfer records, never at opening.
    LinkObservation = Struct.new(:link, :libraries)

    # The outcome of an audit.
    Result = Struct.new(:status, :trajectories, :conflicts, :orphan_links,
      :copies, :events) do
      def confirmed?
        status == :confirmed
      end

      def ambiguous?
        status == :ambiguous
      end

      def unsolvable?
        status == :unsolvable
      end

      # Final library of every copy according to the first trajectory.
      # Returns nil when no complete trajectory exists.
      def final_locations
        trajectories.first.final_locations(copies) unless trajectories.empty?
      end
    end

    def initialize
      @copies = {}
      @events = []
      @opening_links = Set.new
      @link_owner = {}
      @link_libraries = Hash.new { |hash, key| hash[key] = Set.new }
    end

    # Register a physical copy known at file open.
    #
    # [id] stable identifier used in trajectories (e.g. "jia")
    # [origin_library] library holding the copy at file open
    # [origin_copy_number] original copy/part number, or nil if unknown
    # [barcodes] barcodes observed on the copy at opening (may be empty,
    #   and the same barcode may be listed for two copies)
    # [origins] original 852/876 field provenance ids (the opening $8
    #   link numbers) that identify this copy's original fields
    def add_copy(id, origin_library:, origin_copy_number: nil,
      barcodes: [], origins: [])
      @copies[id] = Copy.new(id, origin_library, origin_copy_number,
        Array(barcodes).map(&:to_s), Array(origins).map(&:to_s))
      @copies[id].origins.each do |link|
        @opening_links << link
        @link_owner[link] = id
        @link_libraries[link] << origin_library
      end
      self
    end

    # Register a transfer event in the known chronological order.
    #
    # [seq] ordering key, lower happens first
    # [from] sending library; [to] receiving library
    # [barcode] barcode named on the slip, or nil
    # [allowed_origins] original-field provenance ids the slip allows for
    #   the moved item (empty means no provenance restriction)
    # [copy_number] the part of the physical copy number that is known,
    #   or nil
    # [partial] when true, copy_number is only a known prefix/fragment of
    #   the original number instead of the full number
    # [links] 852/876 $8 link numbers carried by the slip
    def add_event(seq, from:, to:, barcode: nil, allowed_origins: [],
      copy_number: nil, partial: false, links: [])
      event = Event.new(seq, from, to, barcode,
        Array(allowed_origins).map(&:to_s), copy_number, partial,
        Array(links).map(&:to_s))
      event.links.each do |link|
        @link_libraries[link] << from
        @link_libraries[link] << to
      end
      @events << event
      @events.sort_by!(&:seq)
      self
    end

    # Build an audit from MARC::Record objects of the same title.
    #
    # Conventions used:
    # * the first +opening_count+ records describe one copy each, with an
    #   852 ($a library, $8 link) paired to an 876 ($a original copy
    #   number, $p barcode, $8 link);
    # * every later record is one transfer event: 852 $a is the receiving
    #   library, 876 $p the barcode, 876 $a the known copy number (absent
    #   when unknown), and $8 values on 852/876 are the link numbers.
    #
    # Transfer slips encode the sending library and allowed provenances
    # differently per institution, so they are supplied per transfer
    # record (zero-based index among transfer records):
    #
    #   audit = MARC::TransferAudit.from_marc(records, opening_count: 2,
    #     from_by_index: {0 => "east", 1 => "east", 2 => "west"},
    #     origins_by_index: {0 => ["link-jia", "link-yi"]},
    #     partial_by_index: {1 => true})
    def self.from_marc(records, opening_count:, from_by_index: {},
      origins_by_index: {}, partial_by_index: {})
      audit = new
      records.each_with_index do |record, index|
        if index < opening_count
          add_opening_copy(audit, record, index)
        else
          add_transfer_event(audit, record, index - opening_count,
            from_by_index, origins_by_index, partial_by_index)
        end
      end
      audit
    end

    # Run the audit and return a Result.
    def solve
      state = opening_state
      trajectories = []
      failures = []
      search(state, 0, [], trajectories, failures)
      trajectories.uniq! { |trajectory| trajectory.moves.map(&:copy_id) }

      result_status = if trajectories.empty?
        :unsolvable
      elsif trajectories.size == 1
        :confirmed
      else
        :ambiguous
      end
      Result.new(result_status,
        trajectories.first(2),
        result_status == :unsolvable ? build_conflicts(failures) : [],
        orphan_link_observations,
        @copies,
        @events)
    end

    private

    def opening_state
      state = {}
      @copies.each_value { |copy| state[copy.id] = copy.origin_library }
      state
    end

    def search(state, index, path, trajectories, failures)
      if index >= @events.size
        trajectories << Trajectory.new(path)
        return
      end

      event = @events[index]
      candidates = @copies.values.select do |copy|
        state[copy.id] == event.from && eligible?(copy, event)
      end

      if candidates.empty?
        failures << build_failure(event, state, path)
        return
      end

      candidates.each do |copy|
        next_state = state.dup
        next_state[copy.id] = event.to
        renumbered = event.links.select do |link|
          @link_owner.key?(link) && @link_owner[link] != copy.id
        end
        move = Move.new(event.seq, copy.id, event.from, event.to, renumbered)
        search(next_state, index + 1, path + [move], trajectories, failures)
      end
    end

    def eligible?(copy, event)
      barcode_compatible?(copy, event) &&
        origin_compatible?(copy, event) &&
        copy_number_compatible?(copy, event)
    end

    # A barcode only excludes a copy when that copy has known barcodes and
    # the slip names a different one. A copy without a recorded barcode
    # cannot be excluded, because one barcode may label two copies.
    def barcode_compatible?(copy, event)
      return true if event.barcode.nil?
      return true if copy.barcodes.empty?
      copy.barcodes.include?(event.barcode.to_s)
    end

    def origin_compatible?(copy, event)
      return true if event.allowed_origins.empty?
      return true if copy.origins.empty?
      (copy.origins & event.allowed_origins).any?
    end

    def copy_number_compatible?(copy, event)
      return true if event.copy_number.nil?
      return true if copy.origin_copy_number.nil?
      if event.partial
        copy.origin_copy_number.start_with?(event.copy_number.to_s)
      else
        copy.origin_copy_number == event.copy_number
      end
    end

    def build_failure(event, state, path)
      present = @copies.values.select { |copy| state[copy.id] == event.from }
      reasons = if present.empty?
        ["no copy is present at source library #{event.from}"]
      else
        present.map do |copy|
          "copy #{copy.id}: #{exclusion_reasons(copy, event).join('; ')}"
        end
      end
      Conflict.new(event.seq, reasons, path.map(&:seq))
    end

    def exclusion_reasons(copy, event)
      reasons = []
      unless barcode_compatible?(copy, event)
        reasons << "barcode #{event.barcode} not among #{copy.barcodes.join(',')}"
      end
      unless origin_compatible?(copy, event)
        reasons << "origin fields #{copy.origins.join(',')} outside allowed #{event.allowed_origins.join(',')}"
      end
      unless copy_number_compatible?(copy, event)
        reasons << "copy number #{copy.origin_copy_number} conflicts with #{event.copy_number}"
      end
      reasons
    end

    def build_conflicts(failures)
      grouped = failures.group_by(&:event_seq)
      grouped.map do |seq, conflicts|
        Conflict.new(seq,
          conflicts.flat_map(&:reasons).uniq,
          conflicts.flat_map(&:blocked_by).uniq)
      end.sort_by(&:event_seq)
    end

    def orphan_link_observations
      @link_libraries.reject { |link, _| @opening_links.include?(link) }
        .map { |link, libraries| LinkObservation.new(link, libraries.to_a.sort) }
        .sort_by(&:link)
    end

    class << self
      private

      def add_opening_copy(audit, record, index)
        field_852 = record.fields("852").first
        field_876 = record.fields("876").first
        links = link_values(field_852, field_876)
        barcodes = field_876.nil? ? [] : subfield_values(field_876, "p")
        audit.add_copy("copy-#{index + 1}",
          origin_library: field_852 && field_852["a"],
          origin_copy_number: field_876 && field_876["a"],
          barcodes: barcodes,
          origins: links)
      end

      def add_transfer_event(audit, record, transfer_index,
        from_by_index, origins_by_index, partial_by_index)
        field_852 = record.fields("852").first
        field_876 = record.fields("876").first
        audit.add_event(transfer_index + 1,
          from: from_by_index[transfer_index],
          to: field_852 && field_852["a"],
          barcode: field_876 && field_876["p"],
          allowed_origins: origins_by_index[transfer_index] || [],
          copy_number: field_876 && field_876["a"],
          partial: partial_by_index[transfer_index] || false,
          links: link_values(field_852, field_876))
      end

      def link_values(*fields)
        fields.compact.flat_map { |field| subfield_values(field, "8") }.uniq
      end

      def subfield_values(field, code)
        field.select { |subfield| subfield.code == code }.map(&:value)
      end
    end
  end
end
