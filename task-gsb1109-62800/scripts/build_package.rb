#!/usr/bin/env ruby
# frozen_string_literal: true

# Builds the three X12 004010 856 files for GSB1109-PERSONAL-62800 from
# evidence/shipment-plan.json:
#   edi/asn-batch-a-old.856.edi      (old handover batch A, own HL sequence)
#   edi/asn-batch-b-new.856.edi       (new handover batch B, own HL sequence)
#   edi/combined-month-end.856.edi    (month-end combined archive, unique HL ids)
# Also emits edi/hl-id-map.json and logs/hl-locators.json.

require "json"
require "fileutils"

PACKAGE_ROOT = File.expand_path("..", __dir__)
PLAN_PATH    = File.join(PACKAGE_ROOT, "evidence", "shipment-plan.json")

plan = JSON.parse(File.read(PLAN_PATH))

ELEMENT_SEP = "*"
COMPONENT_SEP = ":"
SEGMENT_TERM = "~"

def emit_segment(fields)
  fields.join(ELEMENT_SEP) + SEGMENT_TERM + "\n"
end

# X12 004010 element data is ASCII; Stupidedi's tokenizer truncates high-byte
# characters in description elements. Keep the EDI machine artifact ASCII-only
# (English gloss); the Chinese readable layer joins the bilingual gloss from
# evidence/shipment-plan.json in render_comparison.rb.
def ascii_gloss(text)
  text.to_s
      .encode("US-ASCII", invalid: :replace, undef: :replace, replace: "")
      .gsub(/[ \t]+/, " ")
      .strip
end

# ISA framing follows the X12 convention detected by Stupidedi's stream reader:
# ISA*<eseP> ... 15 elements ... <eseP><ISA16 component sep><segment term>
def emit_isa(env)
  fields = [
    "ISA",
    "00",
    " " * 10,
    "01",
    " " * 10,
    "ZZ",
    env.fetch("isa_sender").to_s.ljust(15),
    "ZZ",
    env.fetch("isa_receiver").to_s.ljust(15),
    env.fetch("isa_date"),
    env.fetch("isa_time"),
    "U",
    "00401",
    env.fetch("isa_control").rjust(9, "0"),
    "0",
    "T",
    COMPONENT_SEP + SEGMENT_TERM
  ]
  fields.join(ELEMENT_SEP) + "\n"
end

def node_segments(node)
  segments = [emit_segment(["HL", node.fetch("hl"), node["parent"].to_s,
                            node.fetch("level"), node.fetch("child", "0")])]

  if node["td1"]
    pack_code, qty = node["td1"]
    segments << emit_segment(["TD1", pack_code, qty])
  end

  (node["refs"] || []).each do |qualifier, value, description|
    fields = ["REF", qualifier, value]
    fields << ascii_gloss(description) unless description.nil? || description.empty?
    segments << emit_segment(fields)
  end

  segments
end

def build_document(doc)
  env = doc.fetch("envelope")
  lines = [emit_isa(env)]
  lines << emit_segment(["GS", "SH", env.fetch("isa_sender"), env.fetch("isa_receiver"),
                         env.fetch("bsn_date"), env.fetch("bsn_time"),
                         env.fetch("gs_control").rjust(9, "0"), "X", "004010"])
  lines << emit_segment(["ST", "856", env.fetch("st_control")])
  lines << emit_segment(["BSN", env.fetch("bsn_purpose", "00"), env.fetch("bsn_id"),
                         env.fetch("bsn_date"), env.fetch("bsn_time")])
  lines << emit_segment(["DTM", env.fetch("dtm_qual", "011"),
                         env.fetch("dtm_date"), env.fetch("dtm_time")])

  # Transaction-set segment count starts with ST, BSN, DTM.
  segment_count = 3
  hl_locators = []

  doc.fetch("nodes").each do |node|
    node_segments(node).each do |segment_text|
      lines << segment_text
      segment_count += 1

      if segment_text.start_with?("HL" + ELEMENT_SEP)
        line_number = lines.sum { |line| line.count("\n") }
        hl_locators << {
          "file" => doc.fetch("output"),
          "hl" => node.fetch("hl"),
          "parent" => node["parent"],
          "level" => node.fetch("level"),
          "line" => line_number,
          "raw" => segment_text.chomp("\n")
        }
      end
    end
  end

  lines << emit_segment(["CTT", env.fetch("ctt_count").to_s])
  segment_count += 1

  se_count = segment_count + 1 # SE itself
  lines << emit_segment(["SE", se_count.to_s, env.fetch("st_control")])
  segment_count += 1

  lines << emit_segment(["GE", "1", env.fetch("gs_control").rjust(9, "0")])
  lines << emit_segment(["IEA", "1", env.fetch("isa_control").rjust(9, "0")])

  output_path = File.join(PACKAGE_ROOT, doc.fetch("output"))
  FileUtils.mkdir_p(File.dirname(output_path))
  File.write(output_path, lines.join)

  {
    "file" => doc.fetch("output"),
    "st_control" => env.fetch("st_control"),
    "isa_control" => env.fetch("isa_control"),
    "se_segment_count" => se_count,
    "hl_count" => doc.fetch("nodes").length,
    "hl_locators" => hl_locators
  }
end

built = []
all_locators = []
%w[source_a source_b combined].each do |key|
  result = build_document(plan.fetch(key))
  built << result
  all_locators.concat(result["hl_locators"])
  puts "built #{result['file']}: #{result['hl_count']} HL nodes, " \
       "SE01=#{result['se_segment_count']}, " \
       "#{File.size(File.join(PACKAGE_ROOT, result['file']))} bytes"
end

map = {
  "plan_id" => plan.fetch("plan_id"),
  "note" => "Each source document keeps its own HL numbering starting at 1; the combined file renumbers every HL to C01..C14 with HL02 pointing at the real combined parent.",
  "documents" => built
}
File.write(File.join(PACKAGE_ROOT, "edi", "hl-id-map.json"), JSON.pretty_generate(map))
File.write(File.join(PACKAGE_ROOT, "logs", "hl-locators.json"), JSON.pretty_generate(all_locators))

puts "wrote edi/hl-id-map.json and logs/hl-locators.json (#{all_locators.length} HL locators)"
