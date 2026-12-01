# frozen_string_literal: true

require "json"
require "set"
require "time"
require "yaml"

require "net/imap"

module Net
  class IMAP

    # Offline auditor for a captured IMAP transcript and the client-side command
    # registration log.
    #
    # It reuses Net::IMAP::ResponseParser to read the raw record and decides
    # which untagged +STATUS+ response may be attributed to which registered
    # +LIST+/+STATUS+ inventory request.  No network connection is opened.
    #
    # See Net::IMAP::StatusAudit.audit and the +exe/imap_status_audit+ command.
    module StatusAudit

      # A mailbox which cannot be selected never receives a STATUS response.
      NO_SELECT_ATTRS = %i[Noselect NonExistent].freeze

      # Maximum number of complete assignments enumerated before the search is
      # truncated; the audit is an offline tool working on small captures.
      SOLUTION_LIMIT = 10_000

      # One parsed line of the captured transcript.
      Record = Struct.new(:lineno, :time, :raw, :kind, :response, :notification,
                          keyword_init: true) do
        def initialize(...)
          super
          self.notification ||= false
        end
      end

      # A client command line (e.g. <tt>C: A1 LIST "" *</tt>) found in the
      # capture; it is evidence only and never parsed as a server response.
      CommandRecord = Struct.new(:tag, :keyword, :args, keyword_init: true)

      # Raised when the transcript contains a line the ResponseParser cannot
      # parse.  The offending line number is always included.
      class MalformedTranscript < Error
        attr_reader :lineno

        def initialize(message, lineno)
          @lineno = lineno
          super("transcript line #{lineno}: #{message}")
        end
      end

      # Raised when the command registration log is invalid or inconsistent.
      class MalformedRegistry < Error
      end

      class << self

        # Reads +transcript_path+ and +registry_path+ from disk and audits them.
        def audit_files(transcript_path, registry_path)
          audit(File.read(transcript_path), File.read(registry_path))
        end

        # Audits a transcript string and a registration YAML string.
        #
        # Returns a plain-data report (hashes/arrays/strings/integers) that is
        # safe to serialize with JSON.
        def audit(transcript_text, registry_yaml)
          transcript = parse_transcript(transcript_text)
          registry   = parse_registry(registry_yaml)
          build_report(transcript, registry)
        end

        # Parses a raw IMAP capture into ordered Record entries.
        #
        # Each protocol line may be prefixed with a bracketed ISO-8601 capture
        # timestamp, e.g. <tt>[2026-12-02T10:00:01Z] * LIST ...</tt>.
        # Blank lines are ignored.  Lines starting with <tt># NOTIFICATION:</tt>
        # are recorded as independent system notifications and never take part
        # in request matching; other +#+-comments are ignored.
        def parse_transcript(text)
          parser = ResponseParser.new
          records = []
          text.each_line.with_index(1) do |line, lineno|
            raw = line.chomp
            next if raw.strip.empty?

            if (comment = notification_comment(raw))
              records << Record.new(
                lineno: lineno, raw: raw, kind: :notification,
                notification: comment,
              )
              next
            end
            next if raw.start_with?("#")

            stamped, time, unstamped = split_timestamp(raw)
            body = (stamped ? unstamped : raw).sub(/[\r\n]+\z/, "")
            if (command = client_command(body))
              records << Record.new(
                lineno: lineno, time: time, raw: raw, kind: :command,
                response: command,
              )
              next
            end
            response =
              begin
                parser.parse("#{body}\r\n")
              rescue Net::IMAP::Error => error
                raise MalformedTranscript.new(error.message, lineno)
              end
            records << Record.new(
              lineno: lineno, time: time, raw: raw,
              kind: response_kind(response), response: response,
            )
          end
          records
        end

        # Parses the client-side registration of issued commands.
        #
        #   requests:
        #     - tag: A1
        #       sent_at: "2026-12-02T10:00:00Z"
        #       mailboxes:
        #         A: [UNSEEN]
        #         B: UNSEEN            # a scalar attribute is accepted too
        def parse_registry(yaml)
          data =
            begin
              YAML.safe_load(yaml)
            rescue Psych::SyntaxError => error
              raise MalformedRegistry, "invalid YAML: #{error.message}"
            end
          raise MalformedRegistry, "top level must be a mapping" unless data.is_a?(Hash)
          entries = data.fetch("requests") do
            raise MalformedRegistry, "missing top level \"requests\" list"
          end
          unless entries.is_a?(Array) && entries.all? { _1.is_a?(Hash) }
            raise MalformedRegistry, "\"requests\" must be a list of mappings"
          end
          entries.each_with_index.map do |entry, index|
            tag = entry["tag"]
            unless tag.is_a?(String) && !tag.empty?
              raise MalformedRegistry, "request ##{index} is missing a string \"tag\""
            end
            sent_at = parse_time(entry["sent_at"], "request #{tag}")
            mailboxes = entry["mailboxes"] || {}
            unless mailboxes.is_a?(Hash)
              raise MalformedRegistry, "request #{tag}: \"mailboxes\" must be a mapping"
            end
            mailboxes = mailboxes.transform_values { Array(_1).map { |attr| String(attr).upcase } }
            { tag: tag, sent_at: sent_at, mailboxes: mailboxes }
          end
        end

        private

        def notification_comment(line)
          match = line.strip.match(/\A#\s*NOTIFICATION\s*:\s*(.*)\z/i)
          match && match[1]
        end

        def client_command(body)
          match = body.match(/\A[Cc]:\s*(\S+)\s+(\S+)(?:\s+(.*))?\z/)
          return nil unless match
          CommandRecord.new(tag: match[1], keyword: match[2].upcase, args: match[3])
        end

        def split_timestamp(line)
          match = line.match(/\A\s*\[([^\]]+)\]\s*(.*)\z/)
          return [false, nil, line] unless match
          [true, Time.iso8601(match[1]), match[2]]
        rescue ArgumentError
          [false, nil, line]
        end

        def response_kind(response)
          case response
          when TaggedResponse      then :tagged
          when UntaggedResponse
            case response.name
            when "LIST", "LSUB"   then :list
            when "STATUS"         then :status
            else                       :other
            end
          else                          :other
          end
        end

        def parse_time(value, where)
          return nil if value.nil?
          Time.iso8601(String(value))
        rescue ArgumentError
          raise MalformedRegistry, "#{where}: invalid ISO-8601 time #{value.inspect}"
        end

        def build_report(records, registry)
          terminals = build_terminals(records)
          requests  = build_requests(records, registry, terminals)
          slots     = requests.flat_map { _1[:slots] }
          # Only successfully completed requests may consume STATUS evidence.
          ok_tags   = requests.select { _1[:state] == "ok" }.map { _1[:tag] }.to_set
          assignable_slots = slots.select { ok_tags.include?(_1[:tag]) }
          if assignable_slots.empty?
            assignments, truncated = [{}], false
          else
            assignments, truncated = enumerate_assignments(assignable_slots)
          end
          certified = assignments.length == 1
          signed    = assignments.first if certified

          requests.each do |request|
            sign_request(request, signed, records)
          end

          {
            records: record_summary(records),
            requests: requests,
            assignments: assignments.map { describe_assignment(_1, records) },
            solution_truncated: truncated,
            certified: certified,
            signed: signed && describe_assignment(signed, records),
            missing_evidence: missing_evidence(records, requests, slots, assignments),
            contested_records: contested_records(records, assignable_slots, assignments),
            unassigned_status_records: unassigned_status_records(records, slots, assignments),
            notifications: records.select { _1.kind == :notification }.map(&:lineno),
          }
        end

        def build_terminals(records)
          records.each_with_object({}) do |record, terminals|
            next unless record.kind == :tagged
            terminals[record.response.tag] ||= record
          end
        end

        def build_requests(records, registry, terminals)
          status_records = records.select { _1.kind == :status }
          registry.map do |spec|
            terminal = terminals[spec[:tag]]
            request = {
              tag: spec[:tag],
              sent_at: spec[:sent_at]&.iso8601,
              terminal: terminal && { lineno: terminal.lineno, name: terminal.response.name },
              state: terminal_state(terminal),
              list_items: [],
              slots: [],
              requested_without_list: [],
              signed: false,
            }
            list_records = records.select do |record|
              record.kind == :list && within_window?(record, spec, terminal)
            end
            list_records.each do |record|
              mailbox_list = record.response.data
              mailbox = mailbox_list.name
              no_select = (mailbox_list.attr & NO_SELECT_ATTRS).any?
              attrs = spec[:mailboxes][mailbox]
              needs_status = !no_select && !attrs.nil? && !attrs.empty?
              request[:list_items] << {
                lineno: record.lineno,
                mailbox: mailbox,
                no_select: no_select,
                needs_status: needs_status,
                requested_attrs: attrs,
              }
              next unless needs_status
              next if request[:slots].any? { _1[:mailbox] == mailbox }
              request[:slots] << build_slot(spec, mailbox, attrs, status_records, terminal)
            end
            listed_names = request[:list_items].map { _1[:mailbox] }
            request[:requested_without_list] =
              spec[:mailboxes].keys.reject { |mailbox| listed_names.include?(mailbox) }
            request
          end
        end

        def terminal_state(terminal)
          return "open" if terminal.nil?
          terminal.response.name == "OK" ? "ok" : "failed"
        end

        def build_slot(spec, mailbox, attrs, status_records, terminal)
          candidates = status_records.filter_map do |record|
            next unless within_window?(record, spec, terminal)
            status_data = record.response.data
            next unless status_data.mailbox == mailbox
            next unless attrs.all? { |attr| status_data.attr.key?(attr) }
            record.lineno
          end
          { tag: spec[:tag], mailbox: mailbox, attrs: attrs, candidates: candidates }
        end

        def within_window?(record, spec, terminal)
          return false if terminal && record.lineno >= terminal.lineno
          if record.time && spec[:sent_at] && record.time < spec[:sent_at]
            return false
          end
          true
        end

        # Backtracking search for every injective assignment of STATUS records
        # to the slots of all successfully completed requests together.
        # Returns the solutions and whether the search hit SOLUTION_LIMIT.
        def enumerate_assignments(slots)
          return [[], false] if slots.empty?
          ordered = slots.sort_by { |slot| [slot[:candidates].length, slot[:tag], slot[:mailbox]] }
          solutions = []
          truncated = false
          used = {}
          search = lambda do |index, assignment|
            if solutions.length >= SOLUTION_LIMIT
              truncated = true
              return
            end
            if index == ordered.length
              solutions << assignment.dup
              return
            end
            slot = ordered[index]
            slot[:candidates].each do |lineno|
              next if used.key?(lineno)
              used[lineno] = true
              assignment[slot_key(slot)] = lineno
              search.call(index + 1, assignment)
              assignment.delete(slot_key(slot))
              used.delete(lineno)
            end
          end
          search.call(0, {})
          [solutions, truncated]
        end

        def slot_key(slot)
          "#{slot[:tag]}:#{slot[:mailbox]}"
        end

        def sign_request(request, signed, records)
          return request unless request[:state] == "ok" && signed
          request[:signed] = request[:slots].all? do |slot|
            signed.key?(slot_key(slot))
          end
          if request[:signed]
            request[:signed_status] = request[:slots].map do |slot|
              lineno = signed.fetch(slot_key(slot))
              record = records.find { _1.lineno == lineno }
              {
                mailbox: slot[:mailbox],
                lineno: lineno,
                raw: record.raw,
                attr: record.response.data.attr,
              }
            end
          end
          request
        end

        def describe_assignment(assignment, records)
          by_lineno = records.each_with_object({}) { |record, map| map[record.lineno] = record }
          assignment.map do |key, lineno|
            record = by_lineno.fetch(lineno)
            tag, mailbox = key.split(":", 2)
            {
              tag: tag,
              mailbox: mailbox,
              lineno: lineno,
              raw: record.raw,
              attr: record.response.data.attr,
            }
          end
        end

        # A request can only be signed when every slot is coverable.  The
        # bipartite graph of slots -> candidate STATUS lines admits a full
        # injective matching iff every connected component has at least as many
        # record nodes as slot nodes (Hall's theorem); deficient components
        # name the slots whose evidence is missing from the volume.
        def missing_evidence(records, requests, slots, assignments)
          request_by_tag = requests.each_with_object({}) { _2[_1[:tag]] = _1 }
          open_slots, closed_slots = slots.partition do |slot|
            request_by_tag.fetch(slot[:tag])[:state] != "ok"
          end
          missing = open_slots.map do |slot|
            request = request_by_tag.fetch(slot[:tag])
            missing_entry(records, slot, request, "request_#{request[:state]}")
          end
          return missing if assignments.length == 1
          deficient_components(closed_slots).each do |component_slots|
            component_slots.each do |slot|
              reason = slot[:candidates].empty? ? "no_in_window_status" : "no_joint_assignment"
              missing << missing_entry(records, slot, request_by_tag.fetch(slot[:tag]), reason)
            end
          end
          missing
        end

        def deficient_components(slots)
          adjacency = slots.each_with_index.with_object({}) do |(slot, index), graph|
            graph[[:slot, index]] = slot[:candidates].map { [:record, _1] }
            slot[:candidates].each do |lineno|
              (graph[[:record, lineno]] ||= []) << [:slot, index]
            end
          end
          components = []
          unseen = adjacency.keys.to_set
          until unseen.empty?
            queue = [unseen.first]
            slot_nodes = []
            record_count = 0
            until queue.empty?
              node = queue.shift
              next unless unseen.delete?(node)
              if node.first == :slot
                slot_nodes << node
              else
                record_count += 1
              end
              queue.concat(adjacency.fetch(node))
            end
            components << slot_nodes if slot_nodes.length > record_count
          end
          components.map { |nodes| nodes.map { |_, index| slots[index] } }
        end

        def missing_entry(records, slot, request, reason)
          {
            tag: slot[:tag],
            mailbox: slot[:mailbox],
            required_attrs: slot[:attrs],
            reason: reason,
            terminal: request[:terminal],
            candidate_linenos: slot[:candidates],
            candidate_raw_lines: records.select { slot[:candidates].include?(_1.lineno) }.map(&:raw),
          }
        end

        def contested_records(records, slots, assignments)
          return [] if assignments.length == 1
          shared = slots.flat_map { _1[:candidates] }.tally.filter_map do |lineno, count|
            lineno if count > 1
          end
          records.select { shared.include?(_1.lineno) }.map do |record|
            { lineno: record.lineno, raw: record.raw }
          end
        end

        def unassigned_status_records(records, slots, assignments)
          candidate_linenos = slots.flat_map { _1[:candidates] }.uniq
          assigned_linenos  = assignments.flat_map(&:values).uniq
          records.select { _1.kind == :status }.map(&:lineno).reject do |lineno|
            candidate_linenos.include?(lineno) || assigned_linenos.include?(lineno)
          end
        end

        def record_summary(records)
          groups = records.group_by(&:kind)
          groups.transform_values { |group| group.map(&:lineno) }
        end

      end
    end
  end
end
