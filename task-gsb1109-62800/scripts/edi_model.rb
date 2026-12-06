# frozen_string_literal: true

# Shared Stupidedi-backed reader for the GSB1109-62800 856 package.
# Opens an X12 004010 856 with the same config as `bin/edi-pp`
# (Config.contrib registers the SH 856 transaction-set definition) and
# flattens the parse tree into ordered segment / HL-block records.
#
# Methods are defined with `extend self` so scripts can either call
# `Gsb1109::EdiModel.parse_856(path)` or `include Gsb1109::EdiModel` and
# call them bare.

require "set"

# Self-bootstrap the gems bundled under <workspace>/.gems (cantor, etc.) so
# the scripts also run with a plain `ruby scripts/verify_with_stupidedi.rb`
# without the GEM_HOME/GEM_PATH exports that scripts/run_all.sh sets.
_BUNDLED_GEM_HOME = File.expand_path("../../.gems/ruby/4.0.0", __dir__)
if File.directory?(_BUNDLED_GEM_HOME)
  Dir.glob(File.join(_BUNDLED_GEM_HOME, "gems", "*", "lib")).each do |gem_lib|
    $LOAD_PATH.unshift(gem_lib) unless $LOAD_PATH.include?(gem_lib)
  end
end

require "stupidedi"

module Gsb1109
  module EdiModel
    extend self

    def workspace_root
      File.expand_path("../..", __dir__)
    end

    def package_root
      File.expand_path("..", __dir__)
    end

    # @return [Hash] parsed document model
    def parse_856(path)
      absolute = File.expand_path(path)
      content = File.binread(absolute)
      config = Stupidedi::Config.contrib(Stupidedi::Config.default)
      parser = Stupidedi::Parser.build(config)
      machine, read_result = parser.read(Stupidedi::Reader.build(content))

      fatal = read_result.respond_to?(:fatal?) && read_result.fatal?
      root = machine.zipper.fetch.root.node

      segment_vals = []
      collect_segments(root, segment_vals)

      raw_lines = File.readlines(absolute, encoding: "UTF-8")
      segments = segment_vals.map do |seg|
        line_no = seg.position ? seg.position.line : nil
        raw_line = line_no ? raw_lines[line_no - 1].to_s.chomp : nil
        {
          id: seg.id,
          valid: seg.valid?,
          invalid_reason: seg.invalid? ? seg.reason : nil,
          line: line_no,
          raw: raw_line,
          texts: seg.segment? && seg.valid? ? seg.children.map { |element| element_text(element) } : []
        }
      end

      hl_blocks = build_hl_blocks(segments)
      se_count = segments.find { |s| s[:id] == :SE }&.dig(:texts, 0)&.to_i

      {
        path: absolute,
        relative_path: relative_to_package(absolute),
        fatal: fatal,
        read_result: read_result,
        segments: segments,
        invalid_segments: segments.reject { |s| s[:valid] },
        hl_blocks: hl_blocks,
        se_segment_count: se_count,
        total_segment_lines: raw_lines.size
      }
    end

    def element_text(element)
      return "" if element.nil?
      if element.respond_to?(:composite?) && element.composite?
        return "" if element.respond_to?(:empty?) && element.empty?
        element.children.map { |child| element_text(child) }.join(":")
      elsif element.respond_to?(:to_s)
        element.to_s.to_s
      else
        ""
      end
    end

    def collect_segments(node, acc)
      if node.respond_to?(:segment?) && node.segment?
        acc << node
      elsif node.respond_to?(:children)
        node.children.each { |child| collect_segments(child, acc) }
      end
    end

    # Groups TD1/REF segments that follow each HL into HL blocks, in file order.
    def build_hl_blocks(segments)
      blocks = []
      current = nil

      segments.each do |seg|
        case seg[:id]
        when :HL
          texts = seg[:texts]
          current = {
            hl: texts[0].to_s,
            parent: texts[1].to_s,
            level: texts[2].to_s,
            child_code: texts[3].to_s,
            line: seg[:line],
            raw: seg[:raw],
            valid: seg[:valid],
            td1: nil,
            refs: []
          }
          blocks << current
        when :TD1
          current&.[]=(:td1, [seg[:texts][0].to_s, seg[:texts][1].to_s])
        when :REF
          current[:refs] << seg[:texts] if current
        end
      end

      blocks
    end

    def ref_map(block)
      map = {}
      block[:refs].each do |ref|
        qualifier = ref[0].to_s
        value = ref[1].to_s
        map[qualifier] = value unless map.key?(qualifier)
      end
      map
    end

    # All REF values for a qualifier (REF repeats are allowed).
    def ref_values(block, qualifier)
      block[:refs].select { |ref| ref[0].to_s == qualifier }.map { |ref| ref[1].to_s }
    end

    # Decodes a ZZ extension value such as "COV=PIECE/PC-A204-0203".
    def zz_payload(value)
      key, rest = value.to_s.split("=", 2)
      parts = rest.to_s.split("/")
      [key, parts]
    end

    def node_code(block)
      zz = ref_map(block)["ZZ"].to_s
      if zz.start_with?("NODE=")
        zz.split("=", 2)[1]
      else
        ref_map(block)["SE"] || ref_map(block)["08"]
      end
    end

    def combined_hl_index(doc)
      doc[:hl_blocks].each_with_object({}) { |block, index| index[block[:hl]] = block }
    end

    def parent_chain(index, hl_id)
      chain = []
      current_id = hl_id
      seen = Set.new
      while current_id && !current_id.empty? && !seen.include?(current_id)
        seen << current_id
        block = index[current_id]
        break unless block
        chain << block
        current_id = block[:parent]
      end
      chain
    end

    def relative_to_package(absolute)
      package = package_root
      if absolute.start_with?(package + File::SEPARATOR)
        absolute[(package.length + 1)..]
      else
        absolute
      end
    end
  end
end
