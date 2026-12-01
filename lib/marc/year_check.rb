require "json"
require "optparse"
require "time"
require "fileutils"

require_relative "constants"
require_relative "record"
require_relative "datafield"
require_relative "controlfield"
require_relative "subfield"
require_relative "reader"
require_relative "writer"
require_relative "dublincore"

module MARC
  # Offline year verification for cataloging batches (离线核年入口).
  #
  # The entry point reads original MARC21 tickets with Ruby MARC, consumes
  # the already-aligned publication / reprint / translation relationships
  # (exact 001 control numbers and field occurrences), applies loose-leaf
  # date errata as a one-eratum-one-application assignment problem, and
  # reports the jointly feasible issue years per erratum receipt version.
  module YearCheck
    VERSION = "1.0.0"
    WILDCARD = "u"
    DATE_LENGTH = 4

    class Error < StandardError; end
    class InputError < Error; end
    class ReferenceError < Error; end

    # Fetch a value from a Hash that may use String or Symbol keys.
    def self.fetch(hash, *keys)
      return nil unless hash.is_a?(Hash)
      keys.each do |key|
        return hash[key] if hash.key?(key)
        if key.is_a?(Symbol) && hash.key?(key.to_s)
          return hash[key.to_s]
        end
        if key.is_a?(String) && hash.key?(key.to_sym)
          return hash[key.to_sym]
        end
      end
      nil
    end

    # A four-character MARC date mask.
    #
    # The only wildcard is +u+, and each +u+ occupies exactly one digit
    # position: +19u5+ expands to 1905, 1915, ..., 1995 (never to a range
    # of several digits or a variable-length number). Literal digits must
    # match the candidate year's zero-padded four-digit form.
    class DateMask
      attr_reader :pattern

      def initialize(pattern)
        text = pattern.to_s
        unless text.length == DATE_LENGTH &&
               text.chars.all? { |ch| ch == WILDCARD || ch =~ /\A[0-9]\z/ }
          raise ArgumentError,
                "invalid date mask #{pattern.inspect}: expected four characters of digits and '#{WILDCARD}'"
        end
        @pattern = text.freeze
        @candidates = nil
      end

      # Extract a mask/token from free text such as a 264 $c value.
      def self.parse(raw)
        return nil if raw.nil?
        token = raw.to_s[/[0-9#{WILDCARD}]{4}/]
        token ? new(token) : nil
      end

      def wildcard?
        @pattern.include?(WILDCARD)
      end

      def wildcard_positions
        @pattern.each_char.with_index
                  .select { |ch, _i| ch == WILDCARD }
                  .map(&:last)
      end

      # All years matching the mask, sorted.
      def candidates
        return @candidates if @candidates
        choices = @pattern.chars.map do |ch|
          ch == WILDCARD ? ("0".."9").to_a : [ch]
        end
        @candidates = choices.inject([[]]) do |prefixes, options|
          prefixes.flat_map { |prefix| options.map { |digit| prefix + [digit] } }
        end.map { |chars| chars.join.to_i }.sort
      end

      def matches_year?(year)
        digits = format("%04d", year.to_i)
        return false unless digits.length == DATE_LENGTH
        @pattern.each_char.with_index.all? do |ch, index|
          ch == WILDCARD || ch == digits[index]
        end
      end

      # Resolve every wildcard position against a single year, returning the
      # concrete four-character date (e.g. +19u5+ with 1985 -> +1985+).
      def resolve(year)
        digits = format("%04d", year.to_i)
        raise ArgumentError, "#{year} does not match mask #{@pattern}" unless matches_year?(year)
        @pattern.each_char.with_index.map do |ch, index|
          ch == WILDCARD ? digits[index] : ch
        end.join
      end

      def to_s
        @pattern
      end

      def inspect
        "#<#{self.class} #{@pattern}>"
      end

      def ==(other)
        other.is_a?(DateMask) && other.pattern == @pattern
      end
      alias eql? ==
    end

    # An exact reference to a date-bearing original field:
    # a MARC ticket (001), tag, optional indicators/subfield/occurrence and,
    # for 008 fixed fields, the +date1+ (positions 7-10) or +date2+
    # (positions 11-14) window.
    class FieldRef
      attr_reader :ticket, :tag, :slot, :subfield, :occurrence,
                  :ind1, :ind2, :event, :note

      def initialize(attributes = {})
        attributes = {} if attributes.nil?
        @ticket = YearCheck.fetch(attributes, :ticket, "ticket")
        @tag = YearCheck.fetch(attributes, :tag, "tag").to_s
        @slot = YearCheck.fetch(attributes, :slot, "slot")
        @subfield = YearCheck.fetch(attributes, :subfield, "subfield", :code, "code")
        occurrence = YearCheck.fetch(attributes, :occurrence, "occurrence")
        @occurrence = (occurrence || 1).to_i
        @ind1 = YearCheck.fetch(attributes, :ind1, "ind1")
        @ind2 = YearCheck.fetch(attributes, :ind2, "ind2")
        @event = YearCheck.fetch(attributes, :event, "event").to_s
        @note = YearCheck.fetch(attributes, :note, "note")
      end

      def self.coerce(value)
        return value if value.is_a?(FieldRef)
        new(value)
      end

      # Stable identity used for assignment uniqueness and trace linking.
      def key
        [@ticket, @tag, @slot, @subfield, @occurrence, @ind1, @ind2].join("|")
      end

      def to_h
        hash = { "ticket" => @ticket, "tag" => @tag }
        hash["slot"] = @slot if @slot
        hash["subfield"] = @subfield if @subfield
        hash["occurrence"] = @occurrence unless @occurrence == 1
        hash["ind1"] = @ind1 if @ind1 && @ind1 != " "
        hash["ind2"] = @ind2 if @ind2 && @ind2 != " "
        hash["event"] = @event if @event && !@event.empty?
        hash["note"] = @note if @note
        hash
      end

      def label
        if @tag == "008"
          window = case @slot
                   when "date1" then "008[7-10] 日期1"
                   when "date2" then "008[11-14] 日期2"
                   else "008"
                   end
          "#{window} @001=#{@ticket}"
        else
          indicators = "#{@ind1 || ' '}#{@ind2 || ' '}".strip
          "#{@tag}#{indicators.empty? ? '' : ' ' + indicators} $#{@subfield || 'c'}##{@occurrence} @001=#{@ticket}"
        end
      end

      # Locate the referenced field occurrence inside a MARC::Record.
      def locate(record)
        return nil if record.nil?
        fields = record.fields.select { |field| field.tag == @tag }
        if @tag != "008"
          fields = fields.select { |field| field.is_a?(MARC::DataField) }
          fields = fields.select { |field| field.indicator1 == @ind1 } if @ind1 && @ind1 != " "
          fields = fields.select { |field| field.indicator2 == @ind2 } if @ind2 && @ind2 != " "
        end
        field = fields[@occurrence - 1]
        return nil if field.nil?
        [field, @occurrence]
      end

      # Read the real date characters from the referenced field. Never
      # synthesizes characters: everything comes from the parsed MARC record.
      def read_date(record)
        located = locate(record)
        if located.nil?
          return ReadDate.new(present: false, ref: self, source: label)
        end
        field, occurrence = located
        if @tag == "008"
          full = field.value.to_s
          raw = case @slot
                when "date1" then full[7, DATE_LENGTH]
                when "date2" then full[11, DATE_LENGTH]
                else full
                end
          raw = raw.to_s
          characters = raw.strip.empty? ? nil : raw
          mask = characters ? DateMask.new(characters) : nil
          ReadDate.new(present: true, ref: self, source: label, occurrence: occurrence,
                       raw_value: raw, characters: characters, mask: mask)
        else
          code = @subfield || "c"
          values = field.subfields.select { |subfield| subfield.code == code }
                        .map(&:value)
          raw_value = values.join(" ")
          token = raw_value[/[0-9#{WILDCARD}]{4}/]
          mask = token ? DateMask.new(token) : nil
          ReadDate.new(present: true, ref: self, source: label, occurrence: occurrence,
                       raw_value: raw_value, characters: token, mask: mask)
        end
      end
    end

    # The outcome of actually reading a date slot from an original ticket.
    class ReadDate
      attr_reader :present, :ref, :source, :occurrence, :raw_value,
                  :characters, :mask, :error

      def initialize(present:, ref:, source:, occurrence: nil, raw_value: nil,
                     characters: nil, mask: nil, error: nil)
        @present = present
        @ref = ref
        @source = source
        @occurrence = occurrence
        @raw_value = raw_value
        @characters = characters
        @mask = mask
        @error = error
      end

      def years
        @mask ? @mask.candidates : []
      end
    end

    # A date constraint on one edition event (original / translation / reprint).
    class Constraint
      attr_reader :years, :source, :ref, :raw_value, :characters, :kind, :slot_key

      def initialize(years:, source:, ref: nil, raw_value: nil, characters: nil,
                     kind: "date", slot_key: nil)
        @years = Array(years).map(&:to_i).sort.uniq
        @source = source
        @ref = ref
        @raw_value = raw_value
        @characters = characters
        @kind = kind
        @slot_key = slot_key || ref&.key
      end

      def to_h
        {
          "kind" => @kind,
          "source" => @source,
          "ref" => @ref&.to_h,
          "raw_value" => @raw_value,
          "characters" => @characters,
          "years" => @years
        }
      end
    end

    # A loose-leaf date erratum (勘误). Identity is the receipt sheet plus
    # its cited original ticket number; two leaves with identical wording
    # are still distinct Erratum objects and each may be applied once.
    class Erratum
      attr_accessor :receipt_version
      attr_reader :sheet_id, :source_ticket, :wording, :mask, :targets, :index

      def initialize(attributes = {})
        @index = YearCheck.fetch(attributes, :index, "index") || 0
        @sheet_id = YearCheck.fetch(attributes, :sheet_id, "sheet_id", :id, "id") ||
                    "sheet-#{@index + 1}"
        @source_ticket = YearCheck.fetch(attributes, :source_ticket, "source_ticket",
                                         "yuan_piao_hao", "original_ticket")
        @wording = YearCheck.fetch(attributes, :wording, "wording", :text, "text")
        mask_text = YearCheck.fetch(attributes, :mask, "mask", :date_mask, "date_mask")
        raise InputError, "erratum #{@sheet_id} is missing its corrected date mask" if mask_text.nil?
        @mask = DateMask.new(mask_text)
        targets = YearCheck.fetch(attributes, :targets, "targets", :fields, "fields") || []
        @targets = Array(targets).map { |target| FieldRef.coerce(target) }
        raise InputError, "erratum #{@sheet_id} must list at least one allowed original field" if @targets.empty?
        @receipt_version = YearCheck.fetch(attributes, :receipt_version, "receipt_version")
      end

      def self.from_json(text)
        data = JSON.parse(text)
        entries = data.is_a?(Array) ? data : [data]
        entries.each_with_index.map { |entry, index| new(entry.merge("index" => index)) }
      end

      def self.from_file(path)
        from_json(File.read(path, encoding: "UTF-8"))
      end

      # Runtime unique id within a receipt version.
      def uid
        "#{@receipt_version || 'v?'}:#{@sheet_id}:#{@source_ticket || 'no-ticket'}"
      end

      # The identity used by the "identical wording, different original
      # ticket" rule: never deduplicate by mask or wording.
      def identity_key
        [@receipt_version, @sheet_id, @source_ticket, @wording].freeze
      end

      def target_keys
        @targets.map(&:key)
      end

      def correspondences_for(package)
        @targets.map do |ref|
          record = package.record(ref.ticket)
          read = record ? ref.read_date(record) : ReadDate.new(present: false, ref: ref, source: ref.label)
          {
            "ref" => ref.to_h,
            "label" => ref.label,
            "record_present" => !record.nil?,
            "field_present" => read.present,
            "raw_value" => read.raw_value,
            "characters" => read.characters,
            "candidate_years" => read.years,
            "corrected_mask" => @mask.pattern,
            "corrected_years" => @mask.candidates
          }
        end
      end

      def to_h
        {
          "sheet_id" => @sheet_id,
          "source_ticket" => @source_ticket,
          "wording" => @wording,
          "mask" => @mask.pattern,
          "wildcard_positions" => @mask.wildcard_positions,
          "targets" => @targets.map(&:to_h)
        }
      end
    end

    # An offline check package: MARC tickets indexed by 001, the aligned
    # group/relationship manifest, and errata lists per receipt version.
    class Package
      attr_reader :records, :alignment, :errata_versions, :dir, :title

      def initialize(records:, alignment:, errata_versions: {}, dir: nil)
        @records = records || {}
        @alignment = alignment || {}
        @errata_versions = (errata_versions || {}).each_with_object({}) do |(version, list), hash|
          hash[version.to_s] = Array(list)
        end
        @dir = dir
        @title = YearCheck.fetch(@alignment, :title, "title")
      end

      def self.from_directory(dir)
        dir = File.expand_path(dir)
        alignment_path = File.join(dir, "alignment.json")
        raise InputError, "missing alignment manifest: #{alignment_path}" unless File.file?(alignment_path)
        alignment = JSON.parse(File.read(alignment_path, encoding: "UTF-8"))

        records_relative = YearCheck.fetch(alignment, "records_file", "records") || "data/records.mrc"
        records_path = File.join(dir, records_relative)
        records = {}
        if File.file?(records_path)
          MARC::Reader.new(records_path).each do |record|
            ticket = record["001"]&.value&.to_s
            records[ticket] = record if ticket
          end
        end

        versions = {}
        mapping = YearCheck.fetch(alignment, "errata_versions", "errata_versions") || {}
        mapping.each do |version, relative|
          list = Erratum.from_file(File.join(dir, relative))
          list.each { |erratum| erratum.receipt_version = version.to_s }
          versions[version.to_s] = list
        end
        Dir.glob(File.join(dir, "errata", "v*.json")).sort.each do |path|
          version = File.basename(path)[/v?(\d+)/, 1]
          next if versions.key?(version)
          list = Erratum.from_file(path)
          list.each { |erratum| erratum.receipt_version = version }
          versions[version] = list
        end

        new(records: records, alignment: alignment, errata_versions: versions, dir: dir)
      end

      def record(ticket)
        @records[ticket.to_s]
      end

      def version_names
        @errata_versions.keys.sort_by { |version| [version.to_i, version] }
      end

      def latest_version
        version_names.last
      end

      def errata(version)
        key = version.to_s
        raise InputError,
              "no errata receipt version #{key.inspect}; available: #{version_names.join(', ')}" unless @errata_versions.key?(key)
        @errata_versions[key]
      end

      def groups
        Array(YearCheck.fetch(@alignment, "groups", "groups"))
      end

      def standalone
        Array(YearCheck.fetch(@alignment, "standalone", "standalone"))
      end

      def extra_relations
        Array(YearCheck.fetch(@alignment, "relations", "relations"))
      end

      def records_file_path
        return nil unless @dir
        relative = YearCheck.fetch(@alignment, "records_file", "records") || "data/records.mrc"
        path = File.join(@dir, relative)
        File.file?(path) ? path : nil
      end
    end

    # One edition event (original / translation / reprint / standalone).
    class EventModel
      attr_reader :name, :ticket, :role, :constraints, :inequalities, :missing_refs

      def initialize(name:, ticket:, role:)
        @name = name
        @ticket = ticket
        @role = role
        @constraints = []
        @inequalities = []
        @missing_refs = []
      end

      def add_constraint(constraint)
        @constraints << constraint
      end

      # Add +left >= right+ where both are event names.
      def add_inequality(left, right)
        @inequalities << [left, right] unless @inequalities.include?([left, right])
      end
    end

    # A resolved per-group model plus its CSP evaluation under an assignment.
    class GroupModel
      attr_reader :id, :label, :original_ticket, :events, :relations,
                  :copyright_items, :non_publication_264, :original_slot_keys, :package

      def initialize(package, hash)
        @package = package
        @hash = hash
        @id = YearCheck.fetch(hash, "id", "id").to_s
        @label = YearCheck.fetch(hash, "label", "label") || @id
        @original_ticket = YearCheck.fetch(hash, "original_ticket", "original_ticket")
        @events = {}
        @relations = []
        @copyright_items = []
        @non_publication_264 = []
        @original_slot_keys = []
        build!
      end

      def event(name)
        @events[name]
      end

      def slot_keys
        keys = Set.new
        @events.each_value do |event|
          event.constraints.each { |c| keys << c.slot_key if c.slot_key }
        end
        keys
      end

      # The event whose unique year is the batch's stamped issue year.
      def primary_event
        "original"
      end

      # Established original year(s) from all evidence EXCEPT the reprint
      # volumes' transcribed original-year slots (the fields the errata fix).
      def anchor_years
        domains = domains_with(assignment: {}, exclude_original_statements: true)
        propagate(domains)
        domains[primary_event] || []
      end

      # Evaluate the joint date CSP under a global assignment.
      # +assignment+ is an Array of Assignment-like objects responding to
      # #target (FieldRef) and #erratum (Erratum).
      def evaluate(assignment)
        slot_to_erratum = {}
        Array(assignment).each do |assignment_item|
          slot_to_erratum[assignment_item.target.key] = assignment_item.erratum
        end
        domains = domains_with(assignment: slot_to_erratum)
        overrides = []
        slot_to_erratum.each do |slot_key, erratum|
          constraint = find_constraint(slot_key)
          next unless constraint # assignments targeting other groups are not reported here
          overrides << {
            "slot_key" => slot_key,
            "erratum" => erratum.to_h.merge("uid" => erratum.uid),
            "from_characters" => constraint.characters,
            "to_mask" => erratum.mask.pattern
          }
        end
        propagate(domains)
        traces = build_traces(slot_to_erratum)
        empty = domains.select { |_name, years| years.empty? }
        primary_years = domains[primary_event] || []
        stampable = empty.empty? && primary_years.size == 1
        GroupResult.new(self, domains, traces, overrides, empty.keys, stampable, primary_years)
      end

      private

      def build!
        original_event = ensure_event("original", @original_ticket, "original")

        Array(YearCheck.fetch(@hash, "proven_ranges", "proven_ranges")).each do |range_hash|
          ticket = YearCheck.fetch(range_hash, "ticket", "ticket") || @original_ticket
          min = YearCheck.fetch(range_hash, "min", "min")
          max = YearCheck.fetch(range_hash, "max", "max")
          note = YearCheck.fetch(range_hash, "note", "note")
          original_event.add_constraint(
            Constraint.new(
              years: (min.to_i..max.to_i).to_a,
              kind: "range",
              raw_value: "#{min}-#{max}",
              source: "已证范围 #{min}–#{max}（原票 #{ticket}）#{note ? "；#{note}" : ''}"
            )
          )
        end

        Array(YearCheck.fetch(@hash, "volumes", "volumes")).each do |volume|
          role = YearCheck.fetch(volume, "role", "role").to_s
          ticket = YearCheck.fetch(volume, "ticket", "ticket").to_s
          record = @package.record(ticket)

          case role
          when "original"
            ensure_event("original", ticket, "original")
            add_date_refs!("original", ticket, YearCheck.fetch(volume, "date_refs", "date_refs"))
          when "translation"
            name = "translation:#{ticket}"
            ensure_event(name, ticket, "translation")
            add_date_refs!(name, ticket, YearCheck.fetch(volume, "date_refs", "date_refs"))
            add_relation(YearCheck.fetch(volume, "relation", "relation"), name, "original", ticket, record)
          when "reprint"
            own_name = "reprint:#{ticket}"
            ensure_event(own_name, ticket, "reprint")
            add_date_refs!(own_name, ticket, YearCheck.fetch(volume, "date_refs", "date_refs"))
            add_relation(YearCheck.fetch(volume, "relation", "relation"), own_name, "original", ticket, record)
            original_ref_hash = YearCheck.fetch(volume, "original_date_ref", "original_date_ref")
            if original_ref_hash
              ref = FieldRef.coerce(original_ref_hash.merge("ticket" => ticket))
              read = ref.read_date(record)
              if read.present && read.mask
                original_event.add_constraint(
                  Constraint.new(years: read.years, ref: ref, raw_value: read.raw_value,
                                 characters: read.characters,
                                 source: "重印册记录的原版年 #{ref.label}（真实读取字符 #{read.characters.inspect}）")
                )
                @original_slot_keys << ref.key
              elsif read.present
                original_event.add_constraint(
                  Constraint.new(years: [], ref: ref, raw_value: read.raw_value,
                                 characters: read.characters,
                                 source: "重印册原版年字段无法解析 #{ref.label}（#{read.raw_value.inspect}）")
                )
                @original_slot_keys << ref.key
              else
                original_event.missing_refs << ref
              end
            end
          else
            add_date_refs!("original", ticket, YearCheck.fetch(volume, "date_refs", "date_refs"))
          end

          scan_variable_fields(ticket, record)
        end
      end

      def ensure_event(name, ticket, role)
        @events[name] ||= EventModel.new(name: name, ticket: ticket, role: role)
      end

      def add_date_refs!(event_name, ticket, ref_hashes)
        event = @events[event_name] || ensure_event(event_name, ticket, "date")
        Array(ref_hashes).each do |ref_hash|
          ref = FieldRef.coerce(ref_hash.merge("ticket" => ticket))
          record = @package.record(ticket)
          read = ref.read_date(record)
          unless read.present
            event.missing_refs << ref
            next
          end
          if read.mask
            event.add_constraint(
              Constraint.new(years: read.years, ref: ref, raw_value: read.raw_value,
                             characters: read.characters,
                             source: "#{ref.label} 真实读取 #{read.characters.inspect}")
            )
          else
            event.add_constraint(
              Constraint.new(years: [], ref: ref, raw_value: read.raw_value,
                             characters: read.characters,
                             source: "#{ref.label} 未读出四位日期字符（#{read.raw_value.inspect}）")
            )
          end
        end
      end

      def add_relation(relation_hash, left_event, right_event, ticket, record)
        return if relation_hash.nil?
        kind = YearCheck.fetch(relation_hash, "kind", "kind").to_s
        direction = YearCheck.fetch(relation_hash, "direction", "direction")
        target_ticket = YearCheck.fetch(relation_hash, "target_ticket", "target_ticket") ||
                        @original_ticket
        ref_hash = YearCheck.fetch(relation_hash, "ref", "ref")
        ref = ref_hash ? FieldRef.coerce(ref_hash.merge("ticket" => ticket)) : nil

        actual_link = nil
        verified = false
        if ref && record
          located = ref.locate(record)
          if located
            field = located.first
            if field.is_a?(MARC::DataField)
              code = ref.subfield || "w"
              actual_link = field[code]
              verified = actual_link.to_s == target_ticket.to_s
            end
          end
        end

        direction_known = direction == "known" ||
                          %w[translation_of reprint_of].include?(kind) ||
                          direction == "known-direction"
        @relations << {
          "kind" => kind,
          "direction" => direction || (direction_known ? "known" : "unknown"),
          "direction_known" => direction_known,
          "from_ticket" => ticket,
          "target_ticket" => target_ticket,
          "ref" => ref&.to_h,
          "verified" => verified,
          "actual_link_value" => actual_link
        }

        # Only direction-known relationships may contribute date inequalities.
        return unless direction_known
        @events[left_event]&.add_inequality(left_event, right_event)
      end

      # Enforce the 264 rule: only ind2 == '1' publication items feed dates;
      # copyright (ind2 == '4') and other production/distribution/manufacture
      # items are recorded separately and never used for stamping.
      def scan_variable_fields(ticket, record)
        return unless record
        record.fields.each do |field|
          next unless field.is_a?(MARC::DataField) && field.tag == "264"
          ind2 = field.indicator2
          item = {
            "ticket" => ticket,
            "tag" => "264",
            "ind1" => field.indicator1,
            "ind2" => ind2,
            "c" => field["c"],
            "a" => field["a"],
            "b" => field["b"]
          }
          if ind2 == "4"
            item["purpose"] = "copyright"
            item["used_for_stamp"] = false
            @copyright_items << item
          elsif ind2 != "1"
            item["purpose"] = { "0" => "production", "2" => "distribution",
                                "3" => "manufacture" }.fetch(ind2, "other")
            item["used_for_stamp"] = false
            @non_publication_264 << item
          end
        end
      end

      def domains_with(assignment:, exclude_original_statements: false)
        domains = {}
        @events.each do |name, event|
          sets = event.constraints.filter_map do |constraint|
            if exclude_original_statements && @original_slot_keys.include?(constraint.slot_key)
              next
            end
            if assignment && constraint.slot_key && assignment.key?(constraint.slot_key)
              erratum = assignment[constraint.slot_key]
              erratum.mask.candidates.to_set
            else
              constraint.years.to_set
            end
          end
          domain = sets.reduce { |acc, set| acc & set } || Set.new
          domains[name] = domain.to_a.sort
        end
        domains
      end

      # Arc-consistent propagation of the star-shaped >= inequalities
      # (translation/reprint own year >= original issue year).
      def propagate(domains)
        inequalities = @events.values.flat_map(&:inequalities).uniq
        changed = true
        while changed
          changed = false
          inequalities.each do |left, right|
            next unless domains[left] && domains[right]
            left_years = domains[left]
            right_years = domains[right]
            new_right = right_years.select { |year| left_years.any? { |later| later >= year } }
            new_left = left_years.select { |year| right_years.any? { |earlier| earlier <= year } }
            changed = true if new_right.size != right_years.size || new_left.size != left_years.size
            domains[right] = new_right.sort
            domains[left] = new_left.sort
          end
        end
        domains
      end

      def find_constraint(slot_key)
        @events.each_value do |event|
          found = event.constraints.find { |c| c.slot_key == slot_key }
          return found if found
        end
        nil
      end

      def build_traces(slot_to_erratum)
        traces = {}
        @events.each do |name, event|
          traces[name] = event.constraints.map do |constraint|
            effective = if constraint.slot_key && slot_to_erratum.key?(constraint.slot_key)
                          slot_to_erratum[constraint.slot_key].mask.candidates
                        else
                          constraint.years
                        end
            constraint.to_h.merge("effective_years" => effective)
          end
        end
        traces
      end
    end

    # Result of evaluating one group under one erratum assignment.
    class GroupResult
      attr_reader :model, :domains, :traces, :overrides, :empty_events,
                  :stampable, :year, :primary_years

      def initialize(model, domains, traces, overrides, empty_events, stampable, primary_years = nil)
        @model = model
        @domains = domains
        @traces = traces
        @overrides = overrides
        @empty_events = empty_events
        @primary_years = primary_years || domains[model.primary_event] || []
        @year = stampable ? @primary_years.first : nil
        @stampable = stampable
      end

      def to_h
        {
          "group_id" => @model.id,
          "label" => @model.label,
          "original_ticket" => @model.original_ticket,
          "stampable" => @stampable,
          "original_year" => @year,
          "established_original_years" => @model.anchor_years,
          "feasible_dates" => @domains,
          "empty_events" => @empty_events,
          "overrides" => @overrides,
          "constraint_trace" => @traces.values.flatten,
          "relations" => @model.relations,
          "copyright_264" => @model.copyright_items,
          "non_publication_264" => @model.non_publication_264
        }
      end
    end

    # A chosen erratum -> allowed original field application.
    Assignment = Struct.new(:erratum, :target, keyword_init: true) do
      def slot_key
        target.key
      end

      def to_h
        {
          "erratum" => erratum.to_h.merge("uid" => erratum.uid,
                                          "receipt_version" => erratum.receipt_version),
          "target" => target.to_h,
          "target_label" => target.label
        }
      end
    end

    # The top-level offline check for one errata receipt version.
    class Checker
      def initialize(package)
        @package = package
      end

      def run(version)
        version = version.to_s
        errata = @package.errata(version)
        groups = @package.groups.map { |hash| GroupModel.new(@package, hash) }
        standalones = @package.standalone.map { |hash| StandaloneModel.new(@package, hash) }

        solver = AssignmentSearch.new(errata)
        global_solutions = solver.enumerate_global(groups, standalones)

        group_alone = {}
        groups.each do |model|
          group_alone[model.id] = solver.enumerate_group_alone(model)
        end

        conflicts = global_solutions.empty? ? build_conflict_diagnosis(groups, errata) : nil

        unknown_relations = collect_unknown_relations

        # Prefer the feasible joint assignment that actually applies the
        # received errata (each at most once); all solutions stay in the
        # report for audit.
        best_solution = global_solutions.max_by { |solution| solution.assignments.size }

        data = {
          "tool" => "MARC::YearCheck",
          "engine_version" => VERSION,
          "generated_at" => Time.now.utc.iso8601,
          "receipt_version" => version,
          "package" => {
            "dir" => @package.dir,
            "title" => @package.title,
            "record_tickets" => @package.records.keys.sort
          },
          "rules" => {
            "mask_wildcard" => "008 日期掩码中的 u 只替换它所在的那一个数字位置",
            "date_type_r" => "008/06=r 时 008[7-10] 为本次重印年、008[11-14] 为原版年",
            "publication_264" => "264 仅第二指示符为 1 的出版项认作出版日期",
            "copyright" => "版权项（264 ind2=4 等）另查，不进入盖章年约束",
            "single_original_year" => "同一个已证初版只有一个原发行年",
            "translation_order" => "译本年份不得早于其原版年份",
            "erratum_once" => "每份真实勘误只可应用一处；词形相同仍按实际原件号分别查"
          },
          "errata" => errata.map { |e| erratum_report(e) },
          "groups" => groups.map { |model| group_report(model, best_solution) },
          "standalone" => standalones.map { |model| standalone_report(model) },
          "assignments" => best_solution&.assignments&.map(&:to_h) || [],
          "global_solutions_count" => global_solutions.size,
          "global_solutions" => global_solutions.map { |solution| solution.to_h },
          "group_alone" => group_alone.map { |group_id, resolutions|
            {
              "group_id" => group_id,
              "resolutions" => resolutions.map { |resolution| resolution.to_h }
            }
          },
          "conflicts" => conflicts,
          "ignored_evidence" => {
            "unknown_direction_relations" => unknown_relations,
            "copyright_264" => groups.flat_map { |g| g.copyright_items } +
                               standalones.flat_map { |s| s.copyright_items },
            "non_publication_264" => groups.flat_map { |g| g.non_publication_264 } +
                                     standalones.flat_map { |s| s.non_publication_264 }
          },
          "dublin_core_table" => "dublin-core.json（例行 Dublin Core 映射，保持 MARC::DublinCore 照旧）"
        }

        data["verdict"] = global_solutions.any? ? "can_stamp_all" : "cannot_stamp_all"
        data["stamps"] = build_stamps(best_solution, standalones)
        Report.new(data)
      end

      private

      def erratum_report(erratum)
        used = nil
        correspondences = erratum.correspondences_for(@package)
        {
          "sheet_id" => erratum.sheet_id,
          "uid" => erratum.uid,
          "source_ticket" => erratum.source_ticket,
          "wording" => erratum.wording,
          "mask" => erratum.mask.pattern,
          "mask_candidates" => erratum.mask.candidates,
          "correspondences" => correspondences,
          "genuine_correspondence_count" => correspondences.count { |c| c["field_present"] }
        }
      end

      def group_report(model, solution)
        result = solution&.group_results&.find { |r| r.model.id == model.id }
        if result
          result.to_h.merge("assignment" => solution.assignments_for_group(model.id)&.map(&:to_h) || [])
        else
          # No global solution uses this group: report its raw model traces so
          # the report still lists every related volume's read dates.
          fallback = model.evaluate([])
          fallback.to_h.merge("assignment" => [])
        end
      end

      def standalone_report(model)
        result = model.evaluate([])
        result.to_h
      end

      def collect_unknown_relations
        @package.extra_relations.map do |relation_hash|
          direction = YearCheck.fetch(relation_hash, "direction", "direction")
          kind = YearCheck.fetch(relation_hash, "kind", "kind")
          ref_hash = YearCheck.fetch(relation_hash, "ref", "ref")
          ref = ref_hash ? FieldRef.coerce(ref_hash) : nil
          from_ticket = YearCheck.fetch(relation_hash, "from_ticket", "from_ticket")
          target_ticket = YearCheck.fetch(relation_hash, "target_ticket", "target_ticket")
          verified = false
          actual = nil
          if ref
            record = @package.record(from_ticket)
            located = ref.locate(record) if record
            if located
              field = located.first
              if field.is_a?(MARC::DataField)
                code = ref.subfield || "w"
                actual = field[code]
                verified = actual.to_s == target_ticket.to_s
              end
            end
          end
          {
            "kind" => kind,
            "direction" => direction || "unknown",
            "direction_known" => false,
            "from_ticket" => from_ticket,
            "target_ticket" => target_ticket,
            "ref" => ref&.to_h,
            "verified_link" => verified,
            "actual_link_value" => actual,
            "used_for_year" => false,
            "note" => YearCheck.fetch(relation_hash, "note", "note") ||
                     "方向未知的书目关系，不作为年份证据"
          }
        end
      end

      def build_stamps(solution, standalones)
        stamps = []
        if solution
          solution.group_results.each do |result|
            next unless result.stampable
            assignment = solution.assignments_for_group(result.model.id)&.first
            target = assignment&.target
            before = target ? target.read_date(@package.record(target.ticket)).characters : nil
            stamps << {
              "batch" => result.model.label,
              "group_id" => result.model.id,
              "original_ticket" => result.model.original_ticket,
              "year" => result.year,
              "resolved_date" => format("%04d", result.year),
              "assignment" => assignment ? assignment.to_h : nil,
              "original_field_characters_before" => before,
              "erratum_mask" => assignment&.erratum&.mask&.pattern
            }
          end
        end
        standalones.each do |model|
          result = model.evaluate([])
          next unless result.stampable
          stamps << {
            "batch" => model.label || model.id,
            "group_id" => model.id,
            "original_ticket" => model.original_ticket,
            "year" => result.year,
            "resolved_date" => format("%04d", result.year),
            "assignment" => nil,
            "standalone" => true
          }
        end
        stamps
      end

      # Minimal affected volume group + conflicting original tickets when the
      # whole receipt version cannot stamp every group together.
      def build_conflict_diagnosis(groups, errata)
        conflicting_slots = []
        groups.each do |model|
          anchor = model.anchor_years
          model.original_slot_keys.each do |slot_key|
            constraint = model.events["original"].constraints.find { |c| c.slot_key == slot_key }
            next unless constraint
            raw_years = constraint.years
            next unless (raw_years & anchor).empty?
            ref = constraint.ref
            candidate_errata = errata.select do |e|
              e.targets.any? { |t| t.key == slot_key }
            end
            corrections = candidate_errata.map do |e|
              compatible = (e.mask.candidates & anchor).any?
              {
                "erratum_uid" => e.uid,
                "sheet_id" => e.sheet_id,
                "source_ticket" => e.source_ticket,
                "mask" => e.mask.pattern,
                "compatible_with_established_year" => compatible,
                "would_resolve_to" => e.mask.candidates & anchor
              }
            end
            conflicting_slots << {
              "group_id" => model.id,
              "group_label" => model.label,
              "slot_key" => slot_key,
              "ref" => ref&.to_h,
              "field_label" => ref&.label,
              "conflicting_ticket" => ref&.ticket,
              "raw_characters" => constraint.characters,
              "raw_candidate_years" => raw_years,
              "established_original_years" => anchor,
              "candidate_corrections" => corrections
            }
          end
        end

        matching = CorrectionMatching.new(conflicting_slots, errata).solve
        minimal_tickets = conflicting_slots.map { |slot| slot["conflicting_ticket"] }.compact.uniq
        {
          "reason" => "erratum_resource_conflict",
          "message" => "同一勘误每份只可应用一处；以下原版年字段互相冲突，而本版勘误不足以让每个冲突字段各得一张真实勘误",
          "minimal_affected_volume_group" => minimal_tickets,
          "conflicting_slots" => conflicting_slots,
          "matching" => matching,
          "can_cover_all_conflicts" => matching["covered_slot_keys"].size == conflicting_slots.size,
          "needed_distinct_errata" => conflicting_slots.size,
          "available_errata" => errata.map { |e| e.uid }
        }
      end
    end

    # A standalone (unlinked) volume model; stamped from its own dates only.
    class StandaloneModel < GroupModel
      def initialize(package, hash)
        @id = YearCheck.fetch(hash, "id", "id") || YearCheck.fetch(hash, "ticket", "ticket")
        @label = YearCheck.fetch(hash, "label", "label") || @id
        @original_ticket = YearCheck.fetch(hash, "ticket", "ticket")
        @package = package
        @hash = hash
        @events = {}
        @relations = []
        @copyright_items = []
        @non_publication_264 = []
        @original_slot_keys = []
        ticket = @original_ticket
        event_name = "standalone:#{ticket}"
        ensure_event(event_name, ticket, "standalone")
        add_date_refs!(event_name, ticket,
                       YearCheck.fetch(hash, "date_refs", "date_refs"))
        scan_variable_fields(ticket, package.record(ticket))
      end

      def primary_event
        @events.keys.first
      end
    end

    # Enumerates legal erratum -> target assignments (each erratum at most one
    # application, each target field at most one erratum) and evaluates CSPs.
    class AssignmentSearch
      def initialize(errata)
        @errata = errata
      end

      def enumerate_global(groups, standalones)
        solutions = []
        enumerate(@errata) do |assignments|
          group_results = groups.map { |model| model.evaluate(assignments) }
          standalone_results = standalones.map { |model| model.evaluate(assignments) }
          next unless group_results.all?(&:stampable)
          solutions << Solution.new(assignments, group_results, standalone_results)
        end
        solutions
      end

      def enumerate_group_alone(model)
        allowed_keys = model.slot_keys
        choices_by_erratum = @errata.map do |erratum|
          targets = erratum.targets.select { |target| allowed_keys.include?(target.key) }
          [erratum, targets]
        end
        resolutions = []
        enumerate_choices(choices_by_erratum) do |assignments|
          result = model.evaluate(assignments)
          next unless result.stampable
          resolutions << GroupAloneResolution.new(assignments, result)
        end
        resolutions
      end

      # Yields every legal assignment Array (Assignment objects).
      def enumerate(errata, &block)
        choices = errata.map { |erratum| [erratum, erratum.targets] }
        enumerate_choices(choices, &block)
      end

      private

      def enumerate_choices(choices, index: 0, used_keys: Set.new, current: [], &block)
        if index == choices.size
          block.call(current.dup)
          return
        end
        erratum, targets = choices[index]
        # Leave this erratum unused.
        enumerate_choices(choices, index: index + 1, used_keys: used_keys, current: current, &block)
        targets.each do |target|
          next if used_keys.include?(target.key)
          assignment = Assignment.new(erratum: erratum, target: target)
          enumerate_choices(choices, index: index + 1,
                           used_keys: used_keys + [target.key],
                           current: current + [assignment], &block)
        end
      end
    end

    # A globally valid assignment together with per-group results.
    class Solution
      attr_reader :assignments, :group_results, :standalone_results

      def initialize(assignments, group_results, standalone_results)
        @assignments = assignments
        @group_results = group_results
        @standalone_results = standalone_results
      end

      def assignments_for_group(group_id)
        slot_keys = Set.new
        @group_results.each do |result|
          next unless result.model.id == group_id
          result.model.slot_keys.each { |key| slot_keys << key }
        end
        @assignments.select { |assignment| slot_keys.include?(assignment.slot_key) }
      end

      def to_h
        {
          "assignments" => @assignments.map(&:to_h),
          "groups" => @group_results.map(&:to_h),
          "standalone" => @standalone_results.map(&:to_h)
        }
      end
    end

    class GroupAloneResolution
      attr_reader :assignments, :result

      def initialize(assignments, result)
        @assignments = assignments
        @result = result
      end

      def to_h
        {
          "original_year" => @result.year,
          "feasible_dates" => @result.domains,
          "assignments" => @assignments.map(&:to_h)
        }
      end
    end

    # Bipartite matching between conflicting date slots and errata that are
    # allowed on them and whose corrected mask is compatible with the
    # established anchor year.
    class CorrectionMatching
      def initialize(conflicting_slots, errata)
        @slots = conflicting_slots
        @errata = errata
        @edges = build_edges
      end

      def solve
        match_slot = {}
        match_erratum = {}
        @slots.each do |slot|
          visited = Set.new
          augment(slot["slot_key"], visited, match_slot, match_erratum)
        end
        covered = match_slot.keys
        {
          "covered_slot_keys" => covered,
          "slot_count" => @slots.size,
          "matched" => match_slot.map do |slot_key, erratum_uid|
            { "slot_key" => slot_key, "erratum_uid" => erratum_uid }
          end
        }
      end

      private

      def build_edges
        edges = {}
        @slots.each do |slot|
          slot_key = slot["slot_key"]
          edges[slot_key] = slot["candidate_corrections"]
                                   .select { |c| c["compatible_with_established_year"] }
                                   .map { |c| c["erratum_uid"] }
        end
        edges
      end

      def augment(slot_key, visited, match_slot, match_erratum)
        return false if visited.include?(slot_key)
        visited.add(slot_key)
        @edges[slot_key]&.each do |erratum_uid|
          if match_erratum[erratum_uid].nil? ||
             augment(match_erratum[erratum_uid], visited, match_slot, match_erratum)
            match_slot[slot_key] = erratum_uid
            match_erratum[erratum_uid] = slot_key
            return true
          end
        end
        false
      end
    end

    # The rendered report (JSON data plus Chinese Markdown).
    class Report
      attr_reader :data

      def initialize(data)
        @data = data
      end

      def version
        @data["receipt_version"]
      end

      def verdict
        @data["verdict"]
      end

      def stampable_all?
        verdict == "can_stamp_all"
      end

      def stamps
        @data["stamps"] || []
      end

      def to_json(*args)
        JSON.pretty_generate(@data, *args)
      end

      def markdown
        Renderer.markdown(@data)
      end

      def write(directory, apply: false, package: nil)
        FileUtils.mkdir_p(directory)
        receipt = @data["receipt_version"].to_s
        paths = {
          json: File.join(directory, "year-check-report-v#{receipt}.json"),
          markdown: File.join(directory, "year-check-report-v#{receipt}.md"),
          stamps_json: File.join(directory, "stamps-v#{receipt}.json"),
          stamps_markdown: File.join(directory, "stamps-v#{receipt}.md")
        }
        File.write(paths[:json], to_json)
        File.write(paths[:markdown], markdown)
        File.write(paths[:stamps_json],
                   JSON.pretty_generate("receipt_version" => receipt,
                                       "verdict" => verdict,
                                       "stamps" => stamps))
        File.write(paths[:stamps_markdown], Renderer.stamps_markdown(@data))
        if apply && stampable_all? && package
          marc_path = File.join(directory, "records.stamped-v#{receipt}.mrc")
          StampedWriter.write!(package, @data, marc_path)
          paths[:stamped_marc] = marc_path
        end
        paths
      end
    end

    # Apply the resolved stamp years to a FRESH read of the source MARC file
    # and write a stamped copy; source tickets are never modified in place.
    class StampedWriter
      def self.write!(package, report_data, output_path)
        records_path = package.records_file_path
        assignments = Array(report_data["assignments"])
        year_by_key = {}
        Array(report_data["stamps"]).each do |stamp|
          assignment = stamp["assignment"]
          next unless assignment && assignment["target"]
          year_by_key[FieldRef.new(assignment["target"]).key] = stamp["year"]
        end

        if records_path
          MARC::Writer.new(output_path) do |writer|
            MARC::Reader.new(records_path).each do |record|
              ticket = record["001"]&.value&.to_s
              assignments.each do |assignment_hash|
                ref = FieldRef.new(assignment_hash["target"])
                next unless ref.ticket.to_s == ticket.to_s
                year = year_by_key[ref.key]
                apply_resolved!(record, ref, year) if year
              end
              writer.write(record)
            end
          end
        else
          File.binwrite(output_path, package.records.each_value.map do |record|
            assignments.each do |assignment_hash|
              ref = FieldRef.new(assignment_hash["target"])
              if ref.ticket == record["001"]&.value
                year = year_by_key[ref.key]
                apply_resolved!(record, ref, year) if year
              end
            end
            MARC::Writer.encode(record)
          end.join)
        end
        output_path
      end

      def self.apply_resolved!(record, ref, year)
        located = ref.locate(record)
        return unless located
        field = located.first
        resolved = format("%04d", year.to_i)
        if ref.tag == "008"
          start = ref.slot == "date1" ? 7 : 11
          value = field.value.to_s.dup
          value[start, DATE_LENGTH] = resolved
          field.value = value
        elsif field.is_a?(MARC::DataField)
          code = ref.subfield || "c"
          subfield = field.subfields.find { |sf| sf.code == code }
          if subfield
            subfield.value = resolved
          else
            field.append(MARC::Subfield.new(code, resolved))
          end
        end
      end
    end

    # Routine Dublin Core table export using the unchanged MARC::DublinCore.
    module DublinCoreTable
      def self.records_json(package)
        package.records.values.map do |record|
          dc = record.to_dublin_core
          { "001" => record["001"]&.value }.merge(dc)
        end
      end

      def self.write_json(package, path)
        File.write(path, JSON.pretty_generate(records_json(package)))
        path
      end
    end
  end
end

require_relative "year_check/renderer"
require_relative "year_check/cli"
