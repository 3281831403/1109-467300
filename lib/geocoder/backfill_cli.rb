require "geocoder"
require "optparse"
require "json"
require "fileutils"

module Geocoder
  ##
  # Command line front end for Geocoder::RouteBackfill.
  #
  # Reads a local JSON candidate table and writes the offline backfill table,
  # the review itineraries (at most two), the conflict report and the
  # normalized source records. It never performs a network lookup.
  #
  class BackfillCli
    def self.run(args, out = STDOUT, err = STDERR)
      options = {:format => "table"}

      parser = OptionParser.new do |opts|
        opts.banner = "Usage: geocoder-backfill [options] CANDIDATE_TABLE.json"
        opts.separator ""
        opts.separator "Options:"

        opts.on("-o", "--out DIR",
                "Write backfill.csv, review.csv, result.json, conflict.txt") do |dir|
          options[:out] = dir
        end

        opts.on("--json", "Print the full result as JSON") do
          options[:format] = "json"
        end

        opts.on("--review-csv", "Print review itineraries as CSV") do
          options[:format] = "review_csv"
        end

        opts.on_tail("-h", "--help", "Show this help") do
          out << opts
          out << "\nCoordinates are matched with " \
                 "Geocoder::Calculations.distance_between in kilometres.\n"
          out << "All processing is offline.\n"
          return 0
        end
      end

      begin
        parser.parse!(args)
      rescue OptionParser::ParseError => e
        err << "#{e.message}\n"
        err << parser
        return 2
      end

      if args.size != 1
        err << "Please specify exactly one candidate table.\n"
        err << parser
        return 2
      end

      begin
        result = Geocoder::RouteBackfill.load(args.first)
      rescue Errno::ENOENT
        err << "Candidate table not found: #{args.first}\n"
        return 1
      rescue Geocoder::RouteBackfill::InvalidInput => e
        err << "Invalid candidate table: #{e.message}\n"
        return 1
      end

      write_outputs(result, options[:out]) if options[:out]

      case options[:format]
      when "json"
        out << JSON.pretty_generate(result.to_h) << "\n"
      when "review_csv"
        out << result.review_csv
      else
        out << result.backfill_csv
        if !result.feasible? && options[:out].nil?
          out << conflict_summary(result)
        end
      end

      result.feasible? ? 0 : 3
    end

    def self.write_outputs(result, dir)
      FileUtils.mkdir_p(dir)
      File.write(File.join(dir, "backfill.csv"), result.backfill_csv)
      File.write(File.join(dir, "review.csv"), result.review_csv)
      File.write(File.join(dir, "result.json"),
                 JSON.pretty_generate(result.to_h) + "\n")
      if !result.feasible?
        File.write(File.join(dir, "conflict.txt"), conflict_summary(result))
      end
    end

    def self.conflict_summary(result)
      conflict = result.conflict
      lines = []
      lines << "No complete itinerary. Conflict:"
      conflict["segments"].each do |segment|
        lines << "  segment #{segment["from"]} -> #{segment["to"]} " \
                 "(max #{segment["max_km"]} km)"
      end
      conflict["conflicting_workstations"].each do |ws|
        lines << "  workstation #{ws["workstation_id"]} " \
                 "(#{ws["name"]}), stops #{ws["stop_ids"].join(",")}"
      end
      lines.join("\n") + "\n"
    end
  end
end
