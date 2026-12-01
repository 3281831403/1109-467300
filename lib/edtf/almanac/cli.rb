# A small command-line settlement entry:
#
#   edtf-settle almanac.json
#   edtf-settle almanac.json --json
#   edtf-settle almanac.json --expect 3 2
#   cat almanac.json | edtf-settle -
#
# The input is the JSON document described in EDTF::Almanac.from_json.
require 'json'
require 'optparse'

require 'edtf/almanac/standalone'

module EDTF
  module Almanac

    # The command-line front end.
    class CLI
      def self.start(argv = ARGV, out: $stdout, err: $stderr)
        new(out: out, err: err).run(argv)
      end

      def initialize(out: $stdout, err: $stderr)
        @out = out
        @err = err
      end

      def run(argv)
        options = parse(argv)
        source = options[:input]

        document =
          if source.nil? || source == '-'
            $stdin.read
          else
            File.read(source)
          end

        settlement = Almanac.from_json(document)
        result = settlement.settle(options[:expected])

        if options[:json]
          @out.puts result.to_json
        else
          @out.puts result
        end

        result.consistent? ? 0 : 1
      rescue OptionParser::ParseError, ArgumentError, KeyError, TypeError,
             Errno::ENOENT, JSON::ParserError => error
        @err.puts "edtf-settle: #{error.message}"
        2
      end

      private

      def parse(argv)
        options = { input: nil, expected: nil, json: false }

        parser = OptionParser.new do |option|
          option.banner = "Usage: edtf-settle [FILE|-] [options]"
          option.separator ''
          option.separator 'Options:'

          option.on('--json', 'Print the result as JSON') do
            options[:json] = true
          end

          option.on('--expect COUNT[,COUNT...]', Array,
                    'Expected count for each window, in order') do |counts|
            options[:expected] = counts.map { |count| Integer(count) }
          end

          option.on('-h', '--help', 'Show this help') do
            @out.puts option
            exit 0
          end
        end

        rest = parser.parse(argv)
        options[:input] = rest.first
        options
      end
    end

  end
end
