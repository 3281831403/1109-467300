# frozen_string_literal: true

require 'set'

module BibTeX
  # Audits the scanned images of a journal issue against the +pages+ fields of
  # BibTeX entries.
  #
  # A volume is split into independent page systems (for example the main
  # numeric sequence and an +S+ supplement sequence). Printed page numbers are
  # translated to physical scan slots through one consistent offset per
  # system; until stamped evidence settles the origin, several candidate
  # origins may remain open. A scan slot can only be shared by references to
  # the very same printed page; different printed pages can never share an
  # image, even when abbreviated suffixes happen to match.
  class PageAudit
    # Expands a single BibTeX page range into its individual printed pages.
    #
    # Examples:
    #   "109--111" # => ["109", "110", "111"]
    #   "109--11"  # => ["109", "110", "111"]
    #   "S2--S3"   # => ["S2", "S3"]
    #   "A3--5"    # => ["A3", "A4", "A5"]
    module PageExpansion
      module_function

      def expand(range)
        first, last = range.split('--', 2)
        return [first] unless last

        match = /\A(?<prefix>.*?)(?<number>\d+)\z/.match(first)
        return [first, last] unless match

        prefix = match[:prefix]
        first_number = match[:number].to_i

        if /\A\d+\z/.match?(last)
          # Abbreviated suffix: keep the leading digits of the first page and
          # replace its tail, e.g. 109--11 -> 111, A3--5 -> A5.
          digits = match[:number]
          shared_digits = last.length < digits.length ? digits[0...-last.length] : ''
          last_digits = "#{shared_digits}#{last}"
          last_number = last_digits.to_i
          last_page = "#{prefix}#{last_digits}"
        elsif !prefix.empty? && last.start_with?(prefix) &&
              /\A\d+\z/.match?(last[prefix.length..])
          last_number = last[prefix.length..].to_i
          last_page = last
        else
          return [first, last]
        end

        return [first, last_page] if last_number < first_number

        (first_number..last_number).map { |number| "#{prefix}#{number}" }
      end
    end

    # One printed page as seen by a single entry report.
    #
    # +source+ records how the slot was settled:
    # - +:stamp+   fixed by stamped evidence on this very page
    # - +:mapping+ fixed by the system's single consistent offset
    # - +:pending+ several offsets still viable (see +unresolved_slots+)
    # - +:unknown+ the page's system was never registered
    PageReport = Struct.new(:system, :printed_page, :candidate_slots, :slot,
                            :status, :image_present, :unresolved_slots,
                            :shared_with, :source, keyword_init: true) do
      def determined?
        status == :found || status == :missing
      end
    end

    # The full audit outcome for one entry.
    EntryReport = Struct.new(:key, :pages, :found_pages, :missing_pages,
                             :uncertain_pages, keyword_init: true)

    # A frozen audit outcome plus the label under which it was filed.
    Snapshot = Struct.new(:label, :result, keyword_init: true)

    # One independent page system (main sequence, supplement, plate block...).
    #
    # +slots+ are the scan slots at which +base_page+ (page 1, S1, P1...) may
    # start; the same offset convention must hold for every page of the system
    # within one scan.
    class System
      attr_reader :name, :base_page, :slots, :stamps

      def initialize(name, slots, base_page: 1, stamps: {})
        @name = name
        @base_page = base_page
        @slots = slots.sort.uniq
        @stamps = {}
        stamps.each { |page, slot| add_stamp(page, slot) }
      end

      def add_stamp(page, slot)
        number = normalize(page)
        if @stamps.key?(number) && @stamps[number] != slot
          raise ArgumentError,
                "conflicting stamps for printed page #{label(number)}"
        end

        @stamps[number] = slot
      end

      def label(number)
        "#{@name}#{number}"
      end

      def normalize(page)
        text = page.to_s
        text = text.delete_prefix(@name) unless @name.empty?
        Integer(text)
      end

      def slot_for(anchor_slot, number)
        anchor_slot + number - @base_page
      end

      # Anchor slots still compatible with every stamped evidence.
      def stamped_slots
        @slots.select do |anchor_slot|
          @stamps.all? { |number, slot| slot_for(anchor_slot, number) == slot }
        end
      end
    end

    def initialize(image_slots:)
      @image_slots = image_slots.sort.uniq
      @systems = {}
      @entries = {}
      @history = []
      @result = nil
    end

    # Registers a page system. +slots+ are the candidate scan slots for
    # +base_page+ (page 1, S1, P1...); by default the base page is page 1.
    def add_system(name, slots, base_page: 1, stamped: {})
      name = name.to_s
      raise ArgumentError, "page system #{name.inspect} already registered" if @systems.key?(name)

      @systems[name] = System.new(name, slots, base_page: base_page, stamps: stamped)
      reconcile!
      self
    end

    # Adds stamped evidence: +page+ of +system_name+ is physically at +slot+.
    # Every earlier audit snapshot is preserved so previous open questions can
    # be replayed.
    def stamp(system_name, page, slot)
      target_system = system!(system_name)

      @systems.each_value do |other|
        next if other.equal?(target_system)

        other.stamps.each do |number, other_slot|
          next unless other_slot == slot

          raise ArgumentError,
                "slot #{slot} already stamped for #{other.label(number)}"
        end
      end

      target_system.add_stamp(page, slot)
      reconcile!
      self
    end

    # Registers an entry. Accepts a BibTeX::Entry or a key plus a pages string
    # such as "109--111,S2--S3".
    def add_entry(entry_or_key, pages = nil)
      if entry_or_key.respond_to?(:key) && entry_or_key.respond_to?(:[])
        key = entry_or_key.key
        pages ||= entry_or_key[:pages]&.to_s
      else
        key = entry_or_key.to_s
      end

      raise ArgumentError, "entry #{key.inspect} has no pages field" if pages.nil?

      @entries[key] = parse_pages(pages.to_s)
      reconcile!
      self
    end

    def result
      @result
    end

    def entry_report(key)
      @result.entries[key]
    end

    # Freezes the current outcome under +label+ so later stamps cannot alter
    # the open questions documented at review time.
    def snapshot(label)
      snapshot = Snapshot.new(label: label, result: @result)
      @history << snapshot.freeze
      snapshot
    end

    def snapshots
      @history.dup
    end

    def snapshot_at(label)
      @history.find { |snap| snap.label == label }
    end

    private

    def system!(name)
      @systems.fetch(name.to_s) do
        raise ArgumentError, "unknown page system #{name.to_s.inspect}"
      end
    end

    # Returns ordered [system_name, printed_page] pairs for a pages string.
    def parse_pages(pages_string)
      pages_string.split(',').flat_map do |segment|
        range = segment.strip
        next [] if range.empty?

        PageExpansion.expand(range).map do |page|
          system_name = page[/\A\D*/]
          [system_name, page]
        end
      end
    end

    def reconcile!
      referenced = referenced_pages
      anchor_slots = settle_slots(referenced)
      identities = build_identities(referenced, anchor_slots)
      sharing = sharing_entries
      @result = build_result(identities, sharing, anchor_slots)
    end

    def referenced_pages
      pages = Hash.new { |hash, key| hash[key] = Set.new }
      @entries.each_value do |entry_pages|
        entry_pages.each { |system_name, page| pages[system_name] << system_number(system_name, page) }
      end
      @systems.each_value do |system|
        # The base page always occupies a physical slot under any anchor, so
        # it must take part in cross-system collision checks even when no
        # entry references it directly.
        pages[system.name] << system.base_page
        system.stamps.each_key { |number| pages[system.name] << number }
      end
      pages
    end

    def system_number(system_name, page)
      system = @systems[system_name]
      system ? system.normalize(page) : page
    end

    # Narrows candidate anchor slots until no slot places a referenced page on
    # a position already fixed for a different printed page. Stamped facts
    # always win, both within and across page systems.
    def settle_slots(referenced)
      chosen = @systems.to_h { |name, system| [name, system.stamped_slots] }

      validate_stamps!(chosen)

      loop do
        blocked = fixed_slots(referenced, chosen)
        narrowed = chosen.to_h do |name, anchor_slots|
          system = @systems[name]
          numbers = referenced.fetch(name, Set.new)
          viable = anchor_slots.reject do |anchor_slot|
            numbers.any? do |number|
              owner = blocked[system.slot_for(anchor_slot, number)]
              owner && owner != [name, number]
            end
          end
          raise ArgumentError, "no viable anchor left for page system #{name.inspect}" if viable.empty?

          [name, viable]
        end

        break if narrowed == chosen

        chosen = narrowed
      end

      chosen
    end

    def validate_stamps!(chosen_slots)
      @systems.each do |name, system|
        if chosen_slots[name].empty?
          raise ArgumentError, "stamp on page system #{name.inspect} matches no registered slot"
        end
      end

      stamped = {}
      @systems.each_value do |system|
        system.stamps.each do |number, slot|
          identity = [system.name, number]
          previous = stamped[slot]
          if previous && previous != identity
            raise ArgumentError,
                  "slot #{slot} stamped for both #{identity_label(previous)} and #{identity_label(identity)}"
          end

          stamped[slot] = identity
        end
      end
    end

    def identity_label(identity)
      system_name, number = identity
      @systems[system_name].label(number)
    end

    # Maps every physically fixed slot to the printed page occupying it:
    # stamped slots plus referenced pages whose anchor is already unique.
    def fixed_slots(referenced, chosen_slots)
      fixed = {}
      @systems.each_value do |system|
        system.stamps.each { |number, slot| fixed[slot] = [system.name, number] }
      end
      @systems.each_value do |system|
        referenced.fetch(system.name, Set.new).each do |number|
          slots = chosen_slots[system.name].map { |anchor| system.slot_for(anchor, number) }.uniq
          fixed[slots.first] = [system.name, number] if slots.one?
        end
      end
      fixed
    end

    def build_identities(referenced, chosen_slots)
      identities = {}
      referenced.each do |system_name, numbers|
        system = @systems[system_name]
        numbers.each do |number|
          identities[[system_name, number]] =
            if system.nil?
              { candidates: [], determined: false, stamped: false }
            else
              slots = chosen_slots[system_name].map { |anchor| system.slot_for(anchor, number) }.uniq.sort
              { candidates: slots, determined: slots.one?, stamped: system.stamps.key?(number) }
            end
        end
      end
      identities
    end

    def sharing_entries
      sharing = Hash.new { |hash, key| hash[key] = [] }
      @entries.each do |key, pages|
        pages.map { |system_name, page| [system_name, system_number(system_name, page)] }.uniq.each do |identity|
          sharing[identity] << key
        end
      end
      sharing
    end

    def build_result(identities, sharing, anchor_slots)
      entry_reports = @entries.to_h do |key, pages|
        reports = pages.map do |system_name, page|
          number = system_number(system_name, page)
          build_page_report(system_name, page, number, identities[[system_name, number]], sharing)
        end
        [key, build_entry_report(key, reports)]
      end

      mappings = anchor_slots.to_h do |name, anchors|
        system = @systems[name]
        [
          name,
          {
            base_page: system.base_page,
            anchor_slots: anchors.sort,
            settled: anchors.one?,
            stamps: system.stamps.dup
          }
        ]
      end

      Result.new(entry_reports, mappings).freeze
    end

    def build_page_report(system_name, page, number, identity, sharing)
      candidates = identity[:candidates]
      shared = sharing.fetch([system_name, number], []).sort

      if identity.nil? || @systems[system_name].nil?
        return unknown_page_report(system_name, page, shared)
      end

      if identity[:determined]
        slot = candidates.first
        image_present = @image_slots.include?(slot)
        PageReport.new(
          system: system_name,
          printed_page: page,
          candidate_slots: [slot],
          slot: slot,
          status: image_present ? :found : :missing,
          image_present: image_present,
          unresolved_slots: [],
          shared_with: shared,
          source: identity[:stamped] ? :stamp : :mapping
        ).freeze
      else
        PageReport.new(
          system: system_name,
          printed_page: page,
          candidate_slots: candidates,
          slot: nil,
          status: :uncertain,
          image_present: false,
          unresolved_slots: candidates,
          shared_with: shared,
          source: :pending
        ).freeze
      end
    end

    def unknown_page_report(system_name, page, shared)
      PageReport.new(
        system: system_name,
        printed_page: page,
        candidate_slots: [],
        slot: nil,
        status: :unknown_system,
        image_present: false,
        unresolved_slots: [],
        shared_with: shared,
        source: :unknown
      ).freeze
    end

    def build_entry_report(key, reports)
      EntryReport.new(
        key: key,
        pages: reports.map(&:freeze),
        found_pages: reports.select { |report| report.status == :found }.map(&:printed_page),
        missing_pages: reports.select { |report| report.status == :missing }.map(&:printed_page),
        uncertain_pages: reports.select { |report| report.status == :uncertain }.map(&:printed_page)
      ).freeze
    end

    # Snapshot of a full audit; remains valid after later stamps.
    class Result
      attr_reader :entries, :mappings

      def initialize(entries, mappings)
        @entries = entries
        @mappings = mappings
      end

      def [](key)
        @entries[key]
      end

      def complete?(key)
        entry!(key).pages.all?(&:determined?)
      end

      def missing?(key)
        !entry!(key).missing_pages.empty?
      end

      # Candidate anchor slots still open for a page system at this snapshot.
      def open_anchor_slots(system_name)
        mapping!(system_name)[:anchor_slots]
      end

      def settled?(system_name)
        mapping!(system_name)[:settled]
      end

      private

      def entry!(key)
        @entries.fetch(key) { raise ArgumentError, "unknown entry #{key.inspect}" }
      end

      def mapping!(system_name)
        @mappings.fetch(system_name.to_s) do
          raise ArgumentError, "unknown page system #{system_name.to_s.inspect}"
        end
      end
    end
  end
end
