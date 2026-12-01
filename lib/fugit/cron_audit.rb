# frozen_string_literal: true

module Fugit

  class Cron

    # Checks a collection plan for cron triggers that no approval window
    # covers.
    #
    # A plan is a hash of line names to lines. A line is either a cron
    # string/Fugit::Cron or a hash with a `:cron` and optional `:approvals`
    # and `:bans`:
    #
    #   plan = {
    #     'line-a' => {
    #       cron: '30 1 * * * America/New_York',
    #       approvals: [ [ '2024-11-03 05:30:00 UTC',
    #                      '2024-11-03 05:31:00 UTC' ] ],
    #       bans: [] } }
    #
    #   result = Fugit::Cron::WindowAudit.check(
    #     plan, from: '2024-11-03 00:00:00 UTC',
    #     to: '2024-11-04 00:00:00 UTC')
    #
    # `:from`, `:to`, `:approvals` and `:bans` may also live in the plan
    # hash (or be passed to `#check`), and lines may be passed under a
    # `:lines` key:
    #
    #   plan = {
    #     from: '2024-11-03 00:00:00 UTC',
    #     to: '2024-11-04 00:00:00 UTC',
    #     lines: {
    #       'line-a' => {
    #         cron: '30 1 * * * America/New_York',
    #         approvals: [ [ '2024-11-03 05:30:00 UTC',
    #                        '2024-11-03 05:31:00 UTC' ] ] } } }
    #
    # An approval or a ban is a half-open interval `[ start, end )` in UTC:
    # an array of two times, a Range, or a hash with `:start`/`:end`.
    # Timestamps without a zone are interpreted as UTC.
    #
    # A trigger is approved when it lies in an approval interval and in no
    # ban interval. Bans always win over approvals.
    #
    # The checker treats `Fugit::Cron#match?` as the source of truth, but it
    # does not walk long ranges second by second. It subtracts the approval
    # and ban intervals from the requested range and uses
    # `Fugit::Cron#next_time` to jump to the first actual match of each
    # uncovered interval.
    #
    # `#check` returns a `Result`. Failures are reported per line, with the
    # earliest unapproved trigger only, its UTC second, its local time (with
    # the UTC offset of that very second, which matters on a DST fall-back
    # day), and the approvals and/or bans covering it.
    #
    class WindowAudit

      NAME_KEYS = %i[ name id line label key ].freeze
      CRON_KEYS = %i[
        cron cron_s crontab cron_line rule schedule expression spec
      ].freeze
      APPROVAL_KEYS = %i[
        approvals approval approval_windows approved allowed allow
        allow_windows allowances permitted permit_windows
      ].freeze
      BAN_KEYS = %i[
        bans ban ban_windows blocked blackouts blackout blackout_windows
        denied deny deny_windows blockages
      ].freeze
      LINE_KEYS = %i[
        lines crons plan entries items jobs tasks schedules
      ].freeze
      PLAN_KEYS = (
        LINE_KEYS + %i[ from to range approvals bans windows ]
      ).freeze

      # The result of an audit.
      #
      class Result

        attr_reader :from, :to, :lines, :failures, :message
        alias results lines

        def initialize(from, to, lines, failures)

          @from = from
          @to = to
          @lines = lines
          @failures = failures
          @message = make_message
        end

        def ok?; @failures.empty?; end
        alias success? ok?
        alias approved? ok?

        def failure?; ! ok?; end

        def errors; @failures; end
        alias violations errors

        def [](key); to_h[key.to_sym]; end

        def each(&block); to_h.each(&block); end

        def line(name)

          @lines.find { |l| l[:name] == name.to_s }
        end

        def failures_by_line

          @failures.each_with_object({}) { |f, h| h[f[:line]] = f }
        end

        def to_h

          {
            ok: ok?,
            from: iso8601(@from),
            to: iso8601(@to),
            lines: @lines.collect { |l| l[:name] },
            results: @lines,
            failures: @failures,
            message: @message
          }
        end

        def to_json(*args)

          require 'json'
          to_h.to_json(*args)
        end

        # A compact line-by-line report, handy for a terminal.
        #
        def report

          [
            "window #{iso8601(@from)}..#{iso8601(@to)}",
            *@lines.collect { |l|
              status = l[:ok] ? 'ok' : "FAIL #{l[:failure][:utc]}"
              "#{l[:name]}: #{status} (#{l[:cron]})" }
          ].join("\n")
        end

        def to_s; "#{@message}\n#{report}"; end

        private

        def iso8601(epoch)

          Time.at(epoch).utc.strftime('%Y-%m-%dT%H:%M:%SZ')
        end

        def make_message

          if ok?
            "no unapproved cron trigger between #{iso8601(@from)} and " +
            "#{iso8601(@to)} for #{@lines.length} line(s)"
          else
            "unapproved cron trigger(s):\n" +
            @failures
              .collect { |f|
                s = "line #{f[:line].inspect}: #{f[:utc]}"
                s += " (#{f[:local]})" if f[:local]
                s += ", ban #{f[:bans].collect { |w| w[:window] }.join(', ')}" \
                  if f[:bans].any?
                s += ", approval " +
                  f[:approvals].collect { |w| w[:window] }.join(', ') \
                  if f[:approvals].any?
                s }
              .join("\n")
          end
        end
      end

      class << self

        def check(plan=nil, *args, **opts)

          new(**opts).check(plan, *args)
        end
        alias audit check
        alias run check

        # Loads a JSON plan, either from a path or from JSON text.
        #
        def load(source)

          case source
          when Hash then source
          when String, Pathname
            path = source.to_s

            if path.lstrip.start_with?('{')
              load_string(path)
            else
              begin
                load_string(::File.read(path))
              rescue Errno::ENOENT, Errno::EACCES
                fail ArgumentError.new("cannot read plan #{path.inspect}")
              end
            end
          when IO, StringIO then load(source.read)
          else
            fail ArgumentError.new(
              "cannot load a window audit plan from #{source.class}")
          end
        end

        def load_string(text)

          require 'json'

          begin
            ::JSON.parse(text, symbolize_names: true)
          rescue ::JSON::ParserError => err
            fail ArgumentError.new("invalid plan JSON: #{err.message}")
          end
        end
      end

      def initialize(plan=nil, *args, from: nil, to: nil, range: nil,
                     approvals: nil, bans: nil, **opts)

        from, to = args if args.length >= 2
        from, to = args.first.begin, args.first.end \
          if args.length == 1 && args.first.is_a?(::Range)
        from, to = from.begin, from.end if from.is_a?(::Range) && to.nil?
        from, to = to.begin, to.end if to.is_a?(::Range) && from.is_a?(::Range)
        from, to = range.begin, range.end if range

        from = @from if from.nil?
        to = @to if to.nil?

        @plan = plan
        @from = from
        @to = to
        @approvals = approvals
        @bans = bans
        @opts = opts
      end

      def check(plan=@plan, *args, from: nil, to: nil, range: nil,
                window: nil, approvals: nil, bans: nil)

        if plan.is_a?(::Range)

          args = [ plan, *args ]
          plan = nil
        end

        from, to, approvals, bans, range =
          parse_call_args(args, from, to, approvals, bans, range || window)

        plan_from, plan_to, plan_approvals, plan_bans, sources =
          split_plan(plan)

        from ||= plan_from || @from
        to ||= plan_to || @to
        approvals = plan_approvals if approvals.nil?
        approvals = @approvals if approvals.nil?
        bans = plan_bans if bans.nil?
        bans = @bans if bans.nil?

        fail ArgumentError.new(
          'missing :from for the window audit') if from.nil?
        fail ArgumentError.new(
          'missing :to for the window audit') if to.nil?

        from = epoch(from)
        to = epoch(to)

        fail ArgumentError.new(
          ":from (#{from}) must not be after :to (#{to})") if from > to

        lines =
          normalize_lines(sources, approvals, bans, @opts[:lines])

        failures = []
        results = []

        lines.each do |line|

          failure = first_unapproved(line, from, to)

          results << {
            name: line[:name],
            cron: line[:cron].to_cron_s,
            ok: failure.nil?,
            failure: failure
          }
          failures << failure if failure
        end

        Result.new(from, to, results, failures)
      end
      alias audit check
      alias run check

      private

      def parse_call_args(args, from, to, approvals, bans, range)

        extra = args.dup

        if extra.length == 1 && extra.first.is_a?(::Hash)

          h = extra.shift

          from ||= fetch(h, :from, :start, :begin)
          to ||= fetch(h, :to, :end, :finish)
          range ||= fetch(h, :range, :window)
          approvals ||= fetch(h, *APPROVAL_KEYS)
          bans ||= fetch(h, *BAN_KEYS)
        end

        if extra.length == 1 && extra.first.is_a?(::Range)

          from, to = extra.first.begin, extra.first.end
          extra = []
        end

        if extra.length == 1 && extra.first.is_a?(Array) &&
           extra.first.length == 2 &&
           ! line_pair?(extra.first) &&
           extra.first.none? { |e| e.is_a?(::Range) }

          from, to = extra.first
          extra = []
        end

        unless extra.empty?

          from, to = extra if extra.length >= 2
          extra = extra[2..-1] || []

          approvals ||= extra.shift if extra.any?
          bans ||= extra.shift if extra.any?
        end

        if range

          from, to = range.begin, range.end
        end

        [ from, to, approvals, bans, range ]
      end

      def split_plan(plan)

        return [ nil, nil, nil, nil, [] ] if plan.nil?

        return [ plan.begin, plan.end, nil, nil, [] ] \
          if plan.is_a?(::Range)

        return [ nil, nil, nil, nil, plan ] \
          if plan.is_a?(Array)

        return [ nil, nil, nil, nil, [ plan ] ] \
          if plan.is_a?(::Fugit::Cron) || plan.is_a?(String)

        unless plan.is_a?(Hash)

          fail ArgumentError.new(
            "cannot understand plan #{plan.class}, expected a Hash")
        end

        from = fetch(plan, :from)
        to = fetch(plan, :to)
        approvals = fetch(plan, *APPROVAL_KEYS)
        bans = fetch(plan, *BAN_KEYS)

        lines = fetch(plan, *LINE_KEYS)

        if lines.nil?

          h = plan.reject { |k, _| PLAN_KEYS.include?(key_sym(k)) }

          lines =
            if h.empty?
              []
            elsif line_config?(h)
              [ h ]
            else
              h
            end
        end

        [ from, to, approvals, bans, lines ]
      end

      def normalize_lines(sources, global_approvals, global_bans, extra)

        pairs =
          case sources
          when Array
            sources.each_with_index.collect { |s, i|
              if s.is_a?(Hash) && line_config?(s)
                [ (fetch(s, *NAME_KEYS) || i).to_s, s ]
              elsif line_pair?(s)
                [ s[0].to_s, s[1] ]
              else
                [ i.to_s, s ]
              end }
          when Hash then sources.collect { |k, v| [ k.to_s, v ] }
          when ::Fugit::Cron, String then [ [ '0', sources ] ]
          else
            fail ArgumentError.new(
              "cannot understand plan lines #{sources.class}")
          end

        pairs +=
          case extra
          when nil then []
          when Hash then extra.collect { |k, v| [ k.to_s, v ] }
          when Array
            extra.each_with_index.collect { |s, i| [ i.to_s, s ] }
          else
            fail ArgumentError.new(
              "cannot understand extra plan lines #{extra.class}")
          end

        failures = {}

        pairs
          .collect { |name, source| normalize_line(name, source) }
          .each { |line|
            fail ArgumentError.new(
              "duplicate line #{line[:name].inspect}") if failures[line[:name]]
            failures[line[:name]] = true
            line[:approvals] =
              intervals(
                table_for(global_approvals, line) + line[:approvals],
                "approvals for line #{line[:name].inspect}")
            line[:bans] =
              intervals(
                table_for(global_bans, line) + line[:bans],
                "bans for line #{line[:name].inspect}") }
      end

      def line_pair?(source)

        source.is_a?(Array) &&
        source.length == 2 &&
        (source.first.is_a?(String) || source.first.is_a?(Symbol)) &&
        (source.last.is_a?(Hash) ||
         source.last.is_a?(::Fugit::Cron) ||
         source.last.is_a?(String)) &&
        ! (source.last.is_a?(String) && source.last.match?(/:/))
      end

      def normalize_line(default_name, source)

        if source.is_a?(::Fugit::Cron) || source.is_a?(String)

          return {
            name: default_name,
            cron: parse_cron(source),
            approvals: [],
            bans: [] }
        end

        unless source.is_a?(Hash)

          fail ArgumentError.new(
            "cannot understand line #{default_name.inspect}: " +
            "#{source.class}")
        end

        name = (fetch(source, *NAME_KEYS) || default_name).to_s
        cron = fetch(source, *CRON_KEYS)

        fail ArgumentError.new(
          "missing cron for line #{name.inspect}") if cron.nil?

        approvals =
          fetch(source, *APPROVAL_KEYS) ||
          fetch(source, :windows)

        {
          name: name,
          cron: parse_cron(cron),
          approvals: raw_intervals(approvals),
          bans: raw_intervals(fetch(source, *BAN_KEYS))
        }
      end

      def parse_cron(source)

        return source if source.is_a?(::Fugit::Cron)

        cron = ::Fugit::Cron.parse(source)

        return cron if cron

        fail ArgumentError.new("invalid cron #{source.inspect}")
      end

      def table_for(table, line)

        return [] if table.nil?

        return raw_intervals(table) unless table.is_a?(Hash)

        raw_intervals(table[line[:name]] || table[line[:name].to_sym])
      end

      def raw_intervals(value)

        return [] if value.nil?

        if interval?(value)
          [ value ]
        elsif value.is_a?(Array)
          value
        elsif value.is_a?(Hash)
          [ value ]
        else
          fail ArgumentError.new(
            "cannot understand interval list #{value.inspect}")
        end
      end

      def interval?(value)

        value.is_a?(::Range) ||
        (
          value.is_a?(Array) &&
          value.length == 2 &&
          value.none? { |e|
            e.is_a?(Array) || e.is_a?(::Range) || e.is_a?(Hash) }
        )
      end

      def intervals(values, label)

        Array(values)
          .collect { |value| interval_bounds(value, label) }
          .select { |a, b| b > a }
      end

      def interval_bounds(value, label)

        a, b =
          if value.is_a?(::Range)
            [ value.begin, value.end ]
          elsif value.is_a?(Array) && value.length == 2
            value
          elsif value.is_a?(Hash)
            [ fetch(value, :start, :from, :begin, :since, :at),
              fetch(value, :end, :to, :finish, :until) ]
          else
            fail ArgumentError.new(
              "#{label}: cannot understand interval #{value.inspect}")
          end

        fail ArgumentError.new(
          "#{label}: interval has no start") if a.nil?
        fail ArgumentError.new(
          "#{label}: interval has no end") if b.nil?

        [ epoch(a), epoch(b) ]
      end

      def epoch(value)

        case value
        when Integer then value
        when ::Range
          fail ArgumentError.new(
            "cannot use the range #{value.inspect} as a point in time")
        when Time then value.to_i
        when ::EtOrbi::EoTime then value.to_i
        when Date then epoch(value.to_time)
        when Numeric then value.to_i
        when String then epoch_from_string(value)
        else
          fail ArgumentError.new(
            "cannot turn #{value.inspect} into a UTC epoch second")
        end
      end

      def epoch_from_string(string)

        s = string.strip
        str, zone = ::EtOrbi.extract_zone(s)

        if zone
          ::EtOrbi.make_time(str, zone).to_i
        else
          ::EtOrbi.make_time("#{s} UTC").to_i
        end
      end

      def first_unapproved(line, from, to)

        candidate_intervals(
          from, to, line[:approvals], line[:bans])
          .each do |a, b|

            at = first_match(line[:cron], a, b)

            return make_failure(line, at) if at
          end

        nil
      end

      # The parts of [ from, to ) that are not approved: the gaps left by
      # the approvals, plus the parts of the approvals that a ban covers.
      #
      def candidate_intervals(from, to, approvals, bans)

        approvals = merge_intervals(clip(approvals, from, to))
        bans = merge_intervals(clip(bans, from, to))

        gaps = subtract_intervals([ [ from, to ] ], approvals)
        banned = intersect_intervals(approvals, bans)

        merge_intervals(gaps + banned)
      end

      def clip(intervals, from, to)

        intervals
          .collect { |a, b| [ [ a, from ].max, [ b, to ].min ] }
          .select { |a, b| b > a }
      end

      def merge_intervals(intervals)

        intervals
          .sort_by { |a, _| a }
          .each_with_object([]) { |(a, b), acc|
            if acc.any? && a <= acc.last[1]
              acc.last[1] = b if b > acc.last[1]
            else
              acc << [ a, b ]
            end }
      end

      def subtract_intervals(minuend, subtrahend)

        result = []

        minuend.each do |a, b|

          cur = a

          subtrahend.each do |sa, sb|

            next if sb <= cur
            break if sa >= b

            result << [ cur, sa ] if sa > cur
            cur = sb
            break if cur >= b
          end

          result << [ cur, b ] if cur < b
        end

        result
      end

      def intersect_intervals(aa, bb)

        result = []

        aa.each do |a0, a1|
          bb.each do |b0, b1|

            a = [ a0, b0 ].max
            b = [ a1, b1 ].min

            result << [ a, b ] if b > a
          end
        end

        result
      end

      # Returns the earliest epoch second in [ from, to ) for which
      # `cron.match?` is true, or nil.
      #
      # `next_time` is used as a jump oracle. Every candidate is verified
      # with `match?`, so the result always agrees with the scheduler's
      # second-by-second check.
      #
      def first_match(cron, from, to)

        cursor = Time.at(from - 1).utc

        loop do

          t =
            begin
              cron.next_time(cursor)
            rescue RuntimeError
              return nil
            end

          at = t.to_i

          return nil if at >= to

          return at if at >= from && cron.match?(Time.at(at).utc)

          return nil if at <= cursor.to_i

          cursor = Time.at(at).utc
        end
      end

      def make_failure(line, at)

        local = local_time(line[:cron], at)

        approvals = containing(line[:approvals], at)
        bans = containing(line[:bans], at)

        {
          line: line[:name],
          cron: line[:cron].to_cron_s,
          at: at,
          epoch: at,
          utc: Time.at(at).utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
          local: local.strftime('%Y-%m-%dT%H:%M:%S%:z'),
          local_offset: local.strftime('%:z'),
          local_zone: local_zone(line[:cron], local),
          local_s: local.strftime('%Y-%m-%d %H:%M:%S %:z'),
          reason: bans.any? ? :banned : :unapproved,
          approvals: approvals.collect { |a, b| window(a, b) },
          bans: bans.collect { |a, b| window(a, b) }
        }
      end

      def local_time(cron, at)

        ::EtOrbi.make_time(Time.at(at).utc).translate(cron.timezone)
      end

      def local_zone(cron, local)

        cron.timezone ? cron.timezone.name : local.zone.name
      end

      def containing(intervals, at)

        intervals.select { |a, b| a <= at && at < b }
      end

      def window(a, b)

        {
          start: a,
          end: b,
          from: Time.at(a).utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
          to: Time.at(b).utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
          window: "#{Time.at(a).utc.iso8601}..#{Time.at(b).utc.iso8601}"
        }
      end

      def fetch(h, *keys)

        keys.each do |k|
          return h[k] if h.key?(k)
          return h[k.to_s] if h.key?(k.to_s)
        end

        nil
      end

      def key_sym(k); k.to_s.to_sym; end

      def line_config?(h)

        (h.keys.collect { |k| key_sym(k) } & CRON_KEYS).any?
      end
    end

    Audit = WindowAudit
    WindowChecker = WindowAudit
    CoverageAudit = WindowAudit
  end

  CronAudit = Cron::WindowAudit

  class << self

    def audit_cron_windows(plan=nil, *args, **opts)

      ::Fugit::Cron::WindowAudit.check(plan, *args, **opts)
    end
    alias audit_cron_window audit_cron_windows
  end
end
