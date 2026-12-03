# frozen_string_literal: true

require "json"
require "optparse"
require "pathname"

require_relative "syndication_schedule"
require "rss/1.0"
require "rss/syndication"

module GSB
  module ScheduleBatch
    REQUIRED_SY_TAGS = {
      "period" => "sy:updatePeriod",
      "frequency" => "sy:updateFrequency",
      "base" => "sy:updateBase",
    }.freeze

    QUERY_KEYS = %w[query_at query specified_at at from moment].freeze
    BAN_KEYS = %w[bans stop_intervals stops intervals].freeze

    module_function

    def query_value(hash)
      QUERY_KEYS.each do |key|
        value = hash[key] || hash[key.to_sym]
        return value if value && !value.to_s.empty?
      end
      nil
    end

    def ban_value(hash)
      BAN_KEYS.each do |key|
        value = hash[key] || hash[key.to_sym]
        return value if value && !Array(value).empty?
      end
      []
    end

    def discover_feed_paths(values)
      paths = []
      Array(values).each do |value|
        text = value.to_s
        if File.directory?(text)
          %w[rdf rss xml].each do |extension|
            paths.concat(Dir.glob(File.join(text, "**", "*.#{extension}")))
          end
        elsif File.exist?(text)
          paths << File.expand_path(text)
        else
          matches = Dir.glob(text)
          if matches.empty?
            paths << File.expand_path(text)
          else
            paths.concat(matches.map { |path| File.expand_path(path) })
          end
        end
      end
      paths.uniq.sort
    end

    def load_workorder(path)
      return {} if path.nil? || path.to_s.empty?
      JSON.parse(File.read(path, encoding: "UTF-8"))
    rescue Errno::ENOENT
      raise ArgumentError, "work order not found: #{path}"
    rescue JSON::ParserError => error
      raise ArgumentError, "work order is not valid JSON #{path}: #{error.message}"
    end

    def normalize_bans(value)
      Array(value).filter_map do |entry|
        case entry
        when Array
          [entry[0], entry[1]]
        when Hash
          [entry["start"] || entry[:start] || entry["from"] || entry[:from] || entry["begin"] || entry[:begin],
           entry["end"] || entry[:end] || entry["finish"] || entry[:finish] || entry["to"] || entry[:to] || entry["until"] || entry[:until]]
        else
          nil
        end
      end
    end

    def locate_declarations(raw)
      lines = raw.lines
      result = { "channel_line" => nil, "tags" => {} }
      lines.each_with_index do |line, index|
        line_number = index + 1
        if result["channel_line"].nil? && line =~ /<(?:[\w.-]+:)?channel(?:\s|>|\/)/i
          result["channel_line"] = line_number
        end
        %w[updatePeriod updateFrequency updateBase].each do |tag|
          next if result["tags"][tag]
          if line =~ /<(?:[\w.-]+:)?#{tag}(?:\s[^>]*)?>/i
            result["tags"][tag] = line_number
          end
        end
      end
      result
    end

    def site_id_for(path)
      File.basename(path, File.extname(path))
    end

    def extract_feed(path)
      source = File.expand_path(path)
      raw = File.read(source, encoding: "UTF-8")
      location = locate_declarations(raw)
      base_location = {
        "file" => source,
        "channel_line" => location["channel_line"],
        "declaration_lines" => {
          "sy:updatePeriod" => location["tags"]["updatePeriod"],
          "sy:updateFrequency" => location["tags"]["updateFrequency"],
          "sy:updateBase" => location["tags"]["updateBase"],
        },
      }

      begin
        rss = RSS::Parser.parse(raw, false)
      rescue => error
        return {
          "source" => source,
          "site_id" => site_id_for(source),
          "ok" => false,
          "issue" => {
            "code" => "feed_parse_failed",
            "message" => "#{error.class}: #{error.message}",
            "location" => base_location,
            "missing" => [],
          },
        }
      end

      channel = rss&.channel
      if channel.nil?
        return {
          "source" => source,
          "site_id" => site_id_for(source),
          "ok" => false,
          "issue" => {
            "code" => "channel_missing",
            "message" => "RSS document has no channel element",
            "location" => base_location,
            "missing" => REQUIRED_SY_TAGS.values,
          },
        }
      end

      title = channel.respond_to?(:title) ? channel.title.to_s : ""
      link = channel.respond_to?(:link) ? channel.link.to_s : ""

      period_raw = channel.sy_updatePeriod
      frequency_raw = channel.sy_updateFrequency
      base_time = channel.sy_updateBase

      missing = []
      invalid = []

      period = period_raw.nil? ? nil : period_raw.to_s.strip.downcase
      if period.nil? || period.empty?
        missing << "sy:updatePeriod"
      elsif !SyndicationSchedule::PERIODS.include?(period)
        invalid << { "tag" => "sy:updatePeriod", "value" => period_raw, "allowed" => SyndicationSchedule::PERIODS }
      end

      frequency = nil
      if frequency_raw.nil? || frequency_raw.to_s.strip.empty?
        missing << "sy:updateFrequency"
      else
        frequency_text = frequency_raw.to_s.strip
        if frequency_text.match?(/\A\d+\z/) && frequency_text.to_i.positive?
          frequency = frequency_text.to_i
        else
          invalid << { "tag" => "sy:updateFrequency", "value" => frequency_raw }
        end
      end

      base_r = nil
      if base_time.nil?
        missing << "sy:updateBase"
      else
        begin
          base_r = SyndicationSchedule.parse_time(base_time)
        rescue ArgumentError => error
          invalid << { "tag" => "sy:updateBase", "value" => base_time.to_s, "error" => error.message }
        end
      end

      declaration = {
        "updatePeriod" => period_raw,
        "updateFrequency" => frequency_raw,
        "updateBase" => base_time.is_a?(Time) ? SyndicationSchedule.format_utc(base_time.utc.to_r) : base_time,
      }

      if missing.any? || invalid.any?
        return {
          "source" => source,
          "site_id" => site_id_for(source),
          "title" => title,
          "link" => link,
          "ok" => false,
          "declaration" => declaration,
          "issue" => {
            "code" => "missing_or_invalid_syndication_fields",
            "message" => "channel syndication declaration is incomplete or invalid",
            "location" => base_location,
            "missing" => missing,
            "invalid" => invalid,
          },
        }
      end

      schedule = SyndicationSchedule::Schedule.new(base_r, period, frequency)
      {
        "source" => source,
        "site_id" => site_id_for(source),
        "title" => title,
        "link" => link,
        "ok" => true,
        "declaration" => declaration,
        "schedule" => schedule,
      }
    end

    def match_site_config(entry, feed, workorder_dir = Dir.pwd)
      return false unless entry.is_a?(Hash)

      if entry["feed"] || entry[:feed]
        configured = File.expand_path(entry["feed"] || entry[:feed], workorder_dir)
        return configured == feed["source"]
      end

      matcher = entry["match"] || entry[:match] || entry["id"] || entry[:id] || entry["site_id"] || entry[:site_id]
      return true if matcher.nil?

      candidates = [feed["site_id"], feed["title"], feed["link"], feed["source"]].compact
      matcher_text = matcher.to_s
      return candidates.any? { |candidate| candidate == matcher_text } if matcher_text.match?(/\A[\w.-]+\z/)

      needle = matcher_text.downcase
      candidates.any? { |candidate| candidate.to_s.downcase.include?(needle) }
    end

    def site_config_for(workorder, feed, workorder_dir)
      entries = workorder["sites"] || workorder[:sites]
      return {} unless entries.is_a?(Array)

      entries.each do |entry|
        return entry if match_site_config(entry, feed, workorder_dir)
      end
      {}
    end

    def resolve_query_and_bans(workorder, cli_query, cli_bans, feed, workorder_dir)
      config = site_config_for(workorder, feed, workorder_dir)

      query = query_value(config) || query_value(workorder) || cli_query || feed["schedule"].base_r

      config_bans = ban_value(config)
      workorder_bans = ban_value(workorder)
      bans = if config_bans.any? || config.key?("bans") || config.key?(:bans)
               normalize_bans(config_bans)
             else
               normalize_bans(workorder_bans) + cli_bans
             end

      [query, bans]
    end

    def run(feed_values: [], workorder_path: nil, query_at: nil, ban_strings: [], out_path: nil, selftest: false)
      return { "selftest" => selftest } if selftest

      workorder = load_workorder(workorder_path)
      workorder_dir = workorder_path ? File.dirname(File.expand_path(workorder_path)) : Dir.pwd
      cli_bans = ban_strings.map { |item| parse_ban_string(item) }

      workorder_feeds = Array(workorder["feeds"] || workorder[:feeds]).map do |path|
        File.expand_path(path.to_s, workorder_dir)
      end
      feed_paths = discover_feed_paths(Array(feed_values) + workorder_feeds)
      sites = []
      issues = []

      feed_paths.each do |path|
        feed = extract_feed(path)
        if feed["ok"] != true
          issues << feed["issue"]
          sites << {
            "site_id" => feed["site_id"],
            "source" => feed["source"],
            "title" => feed["title"],
            "ok" => false,
            "declaration" => feed["declaration"],
            "issue_code" => feed["issue"]["code"],
          }
          next
        end

        query, bans = resolve_query_and_bans(workorder, query_at, cli_bans, feed, workorder_dir)
        result = SyndicationSchedule.find_earliest_allowed(feed["schedule"], query, bans)

        sites << {
          "site_id" => feed["site_id"],
          "source" => feed["source"],
          "title" => feed["title"],
          "link" => feed["link"],
          "ok" => true,
          "declaration" => feed["declaration"],
          "query_at" => SyndicationSchedule.format_utc(SyndicationSchedule.parse_time(query)),
          "answer" => result["answer"],
          "ban_skips" => result["jumps"],
          "merged_bans" => result["merged_bans"],
        }
      end

      report = {
        "tool" => "gsb-syndication-schedule",
        "generated_at_utc" => SyndicationSchedule.format_utc(Time.now.utc.to_r),
        "feed_count" => feed_paths.size,
        "answered_count" => sites.count { |site| site["ok"] },
        "issue_count" => issues.size,
        "sites" => sites,
        "issues" => issues,
      }

      json = JSON.pretty_generate(report) + "\n"
      if out_path && !out_path.to_s.empty?
        File.write(out_path, json)
      end
      [report, json]
    end

    def parse_ban_string(text)
      parts = text.to_s.split(/[,|]/, 2)
      raise ArgumentError, "ban must be START,END or START|END, got #{text.inspect}" if parts.size != 2

      [parts[0].strip, parts[1].strip]
    end

    def cli(argv)
      options = { feeds: [], bans: [] }
      parser = OptionParser.new do |opts|
        opts.banner = "Usage: gsb-syndication-schedule --feed PATH [--feed PATH ...] [options]"
        opts.on("--feed PATH", "RSS 1.0 feed file, directory, or glob (repeatable)") do |value|
          options[:feeds] << value
        end
        opts.on("--feeds PATHS", "Comma-separated feed paths/directories/globs") do |value|
          options[:feeds].concat(value.split(",").map(&:strip).reject(&:empty?))
        end
        opts.on("--workorder PATH", "JSON work order with query_at and bans") do |value|
          options[:workorder] = value
        end
        opts.on("--query-at TIME", "Override the specified query instant (ISO 8601 UTC)") do |value|
          options[:query_at] = value
        end
        opts.on("--ban START,END", "Extra half-open ban interval [START, END) (repeatable)") do |value|
          options[:bans] << value
        end
        opts.on("--out PATH", "Write JSON report to PATH instead of stdout") do |value|
          options[:out] = value
        end
        opts.on("--selftest", "Run built-in conformance checks and exit") do
          options[:selftest] = true
        end
        opts.on("-h", "--help", "Show this help") do
          puts opts
          return 0
        end
      end

      parser.parse!(argv)

      if options[:selftest]
        puts SyndicationSchedule.selftest
        return 0
      end

      if options[:feeds].empty? && options[:workorder].nil?
        warn parser.help
        warn "error: at least one --feed or a --workorder containing feeds is required (or pass --selftest)"
        return 2
      end

      _report, json = run(
        feed_values: options[:feeds],
        workorder_path: options[:workorder],
        query_at: options[:query_at],
        ban_strings: options[:bans],
        out_path: options[:out],
        selftest: false
      )
      puts json unless options[:out] && !options[:out].to_s.empty?
      0
    rescue ArgumentError => error
      warn "error: #{error.message}"
      2
    end
  end
end
