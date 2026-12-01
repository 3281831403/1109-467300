#!/usr/bin/env ruby
# frozen_string_literal: true

# Regenerates the offline year-check demo package's real MARC21 tickets.
# Run: bundle exec ruby examples/yearcheck/build_fixtures.rb
$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "marc"
require "fileutils"

OUTPUT = File.expand_path("data/records.mrc", __dir__)
FileUtils.mkdir_p(File.dirname(OUTPUT))

def build_008(entry_date, date_type, date1, date2)
  d1 = date1.to_s.ljust(4, " ")[0, 4]
  d2 = date2.to_s.ljust(4, " ")[0, 4]
  value = "#{entry_date}#{date_type}#{d1}#{d2}#{" " * 25}"
  raise ArgumentError, "008 must be 40 chars, got #{value.length}: #{value.inspect}" unless value.length == 40
  value
end

def record(ticket, entry, type, d1, d2, title, publication_date, copyright_date, links = [])
  rec = MARC::Record.new
  rec.leader[9] = "a" # UTF-8 character coding scheme
  rec.append(MARC::ControlField.new("001", ticket))
  rec.append(MARC::ControlField.new("008", build_008(entry, type, d1, d2)))
  rec.append(MARC::DataField.new("245", "0", "0", ["a", title]))
  rec.append(MARC::DataField.new("264", " ", "1",
                                 ["a", "Beijing :"], ["b", "Same Publisher"], ["c", publication_date]))
  rec.append(MARC::DataField.new("264", " ", "4",
                                 ["a", "Beijing :"], ["b", "Same Publisher"], ["c", copyright_date]))
  links.each do |link|
    rec.append(MARC::DataField.new(link[:tag], link[:i1] || "0", link[:i2] || "0",
                                   ["a", link[:label] || title], ["w", link[:w]]))
  end
  rec
end

records = []

# --- Group Jia (甲): first edition mask 19u5 proven 1980-1999 -> 1985;
#     1990 translation; reprint still transcribes original year as 199u.
records << record(
  "GSB1109-A-ORIG", "850101", "s", "19u5", "    ",
  "Jia batch: first edition of the same-publisher set",
  "19u5", "1999"
)
records << record(
  "GSB1109-A-TRANS", "900101", "s", "1990", "    ",
  "Jia batch: translation (1990)",
  "1990", "1990",
  [{ tag: "765", w: "GSB1109-A-ORIG", label: "Original language entry: Jia first edition" }]
)
records << record(
  "GSB1109-A-REP", "080101", "r", "2008", "199u",
  "Jia batch: reprint volume (original year still printed 199u)",
  "2008", "2008",
  [{ tag: "775", w: "GSB1109-A-ORIG", label: "Other edition entry: Jia first edition" }]
)

# --- Group Yi (乙): first edition mask 19u5 proven 1970-1989 -> 1975;
#     1980 translation; reprint still transcribes original year as 198u.
records << record(
  "GSB1109-B-ORIG", "750101", "s", "19u5", "    ",
  "Yi batch: first edition of the same-publisher set",
  "19u5", "1989"
)
records << record(
  "GSB1109-B-TRANS", "800101", "s", "1980", "    ",
  "Yi batch: translation (1980)",
  "1980", "1980",
  [{ tag: "765", w: "GSB1109-B-ORIG", label: "Original language entry: Yi first edition" }]
)
records << record(
  "GSB1109-B-REP", "060101", "r", "2006", "198u",
  "Yi batch: reprint volume (original year still printed 198u)",
  "2006", "2006",
  [{ tag: "775", w: "GSB1109-B-ORIG", label: "Other edition entry: Yi first edition" }]
)

# --- Independent volume: no relationship, clean date, stamped regardless.
records << record(
  "GSB1109-C-SOLO", "920101", "s", "1992", "    ",
  "Independent volume from another publisher",
  "1992", "1992"
)

# --- Direction-unknown relationship decoy: its 1970 date must never be
#     used as year evidence for Jia.
records << record(
  "GSB1109-X-RELATED", "700101", "s", "1970", "    ",
  "Related volume linked by a nonspecific relationship (direction unknown)",
  "1970", "1970",
  [{ tag: "787", w: "GSB1109-A-ORIG", label: "Nonspecific relationship entry" }]
)

MARC::Writer.new(OUTPUT) do |writer|
  records.each { |rec| writer.write(rec) }
end

puts "Wrote #{records.size} MARC21 records to #{OUTPUT}"
