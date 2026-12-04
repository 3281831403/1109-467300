#!/usr/bin/env ruby
# frozen_string_literal: true

# review.rb — migrate archived attachments (obsolete MIME::Types) into a new
# volume under an approval policy, verifying every hop on the actual bytes.
#
# Usage: ruby -Ilib review/review.rb
#
# Only local material is used: the workspace mime-types library and its
# bundled mime-types-data sample. No network access.

require "mime/types"
require "yaml"
require "digest"
require "fileutils"

ROOT = File.expand_path(__dir__)
INCOMING = File.join(ROOT, "incoming")
OUTBOX = File.join(ROOT, "outbox")
POLICY = YAML.safe_load_file(File.join(ROOT, "policy.yml"))

# --- Transfer-encoding (读法) codecs, checked on actual bytes ---------------

module CTE
  class Corrupt < StandardError; end

  DEFAULT = "7bit" # RFC 2045: absent Content-Transfer-Encoding means 7bit

  def self.decode(body, cte)
    case cte
    when "7bit"
      raise Corrupt, "7bit body carries non-ASCII byte(s)" unless body.ascii_only?

      body
    when "8bit", "binary"
      body
    when "base64"
      strict = body.gsub(/\r?\n/, "")
      unless (strict.length % 4).zero? && strict.match?(/\A[A-Za-z0-9+\/]*={0,2}\z/)
        raise Corrupt, "invalid base64 byte(s) in body"
      end

      strict.unpack1("m")
    when "quoted-printable"
      body.unpack1("M")
    else
      raise Corrupt, "unknown Content-Transfer-Encoding #{cte.inspect}"
    end
  rescue ArgumentError => e
    raise Corrupt, "bad #{cte} byte(s): #{e.message}"
  end

  def self.encode(content, cte)
    case cte
    when "7bit"
      raise Corrupt, "content is not 7bit-clean" unless content.ascii_only?

      content
    when "8bit", "binary"
      content
    when "base64"
      [content].pack("m0")
    when "quoted-printable"
      [content].pack("M0")
    else
      raise Corrupt, "unknown Content-Transfer-Encoding #{cte.inspect}"
    end
  end
end

# --- Incoming attachment -----------------------------------------------------

class Attachment
  attr_reader :id, :declared_type, :cte, :cte_defaulted, :body, :content,
    :evidence, :endpoints, :verdict, :verdict_reasons

  def initialize(path)
    raw = File.binread(path)
    head, @body = raw.split(/\r?\n\r?\n/, 2)
    headers = head.lines.to_h { |l| k, v = l.chomp.split(":", 2); [k.strip.downcase, v.to_s.strip] }
    @id = headers["x-attachment-id"] || File.basename(path, ".*")
    @declared_type = headers["content-type"].to_s.downcase
    @cte_defaulted = headers["content-transfer-encoding"].to_s.empty?
    @cte = @cte_defaulted ? CTE::DEFAULT : headers["content-transfer-encoding"].downcase
    @evidence = []
    @endpoints = []
    @verdict_reasons = []
  end

  def sha(s) = Digest::SHA256.hexdigest(s)[0, 16]
end

# --- Reviewer -----------------------------------------------------------------

class Reviewer
  REENCODE_COST = POLICY["reencode_cost"]
  TERMINALS = POLICY["terminals"]
  TRANSITIONS = POLICY["transitions"]

  def review(item)
    item.evidence << "declared Content-Type: #{item.declared_type}"
    item.evidence << if item.cte_defaulted
      "Content-Transfer-Encoding field empty -> RFC 2045 default #{item.cte}"
    else
      "declared Content-Transfer-Encoding: #{item.cte}"
    end
    item.evidence << "body bytes: #{item.body.bytesize}, sha256: #{item.sha(item.body)}"

    types = MIME::Types[item.declared_type]
    if types.empty?
      return set_verdict(item, "缺证 (missing evidence)", ["declared type not present in local MIME::Types sample"])
    end
    local = types.first
    item.evidence << "local sample: #{local.content_type} obsolete=#{local.obsolete?} " \
      "registered=#{local.registered?} encoding=#{local.encoding} use_instead=#{Array(local.use_instead).join(",")}"
    unless local.obsolete?
      return set_verdict(item, "缺证 (missing evidence)", ["declared type is not obsolete in the local sample; not an archive item"])
    end

    begin
      item.instance_variable_set(:@content, CTE.decode(item.body, item.cte))
    rescue CTE::Corrupt => e
      return set_verdict(item, "损坏 (corrupt)", ["declared #{item.cte} reading fails on actual bytes: #{e.message}"])
    end
    content = item.content
    non_ascii = content.bytes.count { |b| b > 0x7F }
    item.evidence << "decoded content: #{content.bytesize} bytes, sha256: #{item.sha(content)}" \
      "#{non_ascii.positive? ? ", non-ASCII bytes: #{non_ascii}" : ""}"

    walk(item, item.declared_type, item.cte, content, 0, [], [])

    if item.endpoints.empty?
      set_verdict(item, "缺证 (missing evidence)", item.verdict_reasons)
    else
      set_verdict(item, "完整合法 (fully legal)", [])
    end
  end

  private

  def set_verdict(item, verdict, reasons)
    item.instance_variable_set(:@verdict, verdict)
    item.verdict_reasons.concat(reasons) unless reasons.equal?(item.verdict_reasons)
    item
  end

  def walk(item, type, cte, content, cost, stack, trace)
    if TERMINALS.include?(type)
      local = MIME::Types[type].first
      use_instead = Array(MIME::Types[item.declared_type].first.use_instead)
      if local && local.registered? && !local.obsolete? && use_instead.include?(type)
        item.endpoints << {terminal: type, cte: cte, cost: cost, content: content, trace: trace.dup}
      else
        item.verdict_reasons << "#{type} is not a confirmed modern replacement for #{item.declared_type} in the local sample"
      end
      return
    end

    if stack.include?(type)
      item.verdict_reasons << "cycle: #{(stack + [type]).join(" -> ")} never reaches a modern terminal"
      return
    end

    hops = TRANSITIONS.select { |t| t["from"] == type }
    item.verdict_reasons << "no approved transition out of #{type}" if hops.empty? && !TERMINALS.include?(type)

    hops.each do |hop|
      unless hop["decode"].include?(cte)
        item.verdict_reasons << "#{type} -> #{hop["to"]}: hop only confirms #{hop["decode"].join("/")}, " \
          "cannot explain the actual #{cte} output of the previous step"
        next
      end
      hop["encode"].each do |out_cte|
        begin
          reencoded = CTE.encode(content, out_cte)
          readback = CTE.decode(reencoded, out_cte)
        rescue CTE::Corrupt
          next # this encoding cannot carry the content; try the next one
        end
        next unless readback == content # target reader must retrieve identical content

        extra = hop["cost"] + (out_cte == cte ? 0 : REENCODE_COST)
        walk(item, hop["to"], out_cte, content, cost + extra,
          stack + [type], trace + ["#{type} --(#{cte}->#{out_cte}, cost #{extra})--> #{hop["to"]}"])
      end
    end
  end
end

# --- Run ---------------------------------------------------------------------

items = Dir[File.join(INCOMING, "*.eml")].sort.map { |p| Attachment.new(p) }
reviewer = Reviewer.new
items.each { |i| reviewer.review(i) }
by_id = items.to_h { |i| [i.id, i] }

report = []
report << "# Attachment migration review"
report << ""
report << "Local evidence base: mime-types #{MIME::Types::VERSION} with bundled mime-types-data (offline)."
report << ""

items.each do |item|
  report << "## #{item.id}"
  item.evidence.each { |e| report << "- evidence: #{e}" }
  report << "- verdict: #{item.verdict}"
  item.verdict_reasons.each { |r| report << "  - #{r}" }
  item.endpoints.each do |ep|
    report << "  - legal endpoint: #{ep[:terminal]} + #{ep[:cte]}, cost #{ep[:cost]}"
    ep[:trace].each { |t| report << "    - #{t}" }
  end
  report << ""
end

FileUtils.rm_rf(OUTBOX)
FileUtils.mkdir_p(OUTBOX)

POLICY["groups"].each do |group, ids|
  members = ids.map { |id| by_id.fetch(id) }
  report << "## Group #{group} (#{ids.join(", ")})"

  if members.any? { |m| m.endpoints.empty? }
    members.each { |m| report << "- #{m.id}: #{m.verdict} -> original kept, not submitted" }
    report << "- outcome: 保留原件 (no signable reading for every member)"
    report << ""
    next
  end

  common = members.map { |m| m.endpoints.map { |ep| [ep[:terminal], ep[:cte]] } }
    .reduce(:&)
  plan = common.map { |key|
    total = members.sum { |m| m.endpoints.select { |ep| [ep[:terminal], ep[:cte]] == key }.map { |ep| ep[:cost] }.min }
    [key, total]
  }.select { |_, total| total <= POLICY["max_cost"] }.min_by { |_, total| total }

  if plan.nil?
    report << "- no common modern type + reading within cost #{POLICY["max_cost"]} -> originals kept"
    report << "- outcome: 保留原件 (no common reading)"
    report << ""
    next
  end

  (terminal, cte), total = plan
  report << "- common delivery: #{terminal} + #{cte}, group cost #{total} (limit #{POLICY["max_cost"]})"
  members.each do |m|
    ep = m.endpoints.select { |e| e[:terminal] == terminal && e[:cte] == cte }.min_by { |e| e[:cost] }
    body = CTE.encode(ep[:content], cte)
    out = File.join(OUTBOX, "#{m.id}.eml")
    File.binwrite(out, "Content-Type: #{terminal}\nContent-Transfer-Encoding: #{cte}\nX-Attachment-Id: #{m.id}\n\n#{body}\n")
    readback = CTE.decode(File.binread(out).split(/\r?\n\r?\n/, 2)[1].sub(/\r?\n\z/, ""), cte)
    ok = readback == ep[:content]
    report << "- #{m.id}: delivered #{File.join("review/outbox", "#{m.id}.eml")} (cost #{ep[:cost]}); " \
      "receiver read-back #{ok ? "OK" : "MISMATCH"}: decoded sha256 #{m.sha(readback)} vs original #{m.sha(ep[:content])}"
  end
  report << "- outcome: 出件 (submitted)"
  report << ""
end

# Normal MIME type queries must remain usable.
sample = MIME::Types["text/html"].first
report << "## Sanity"
report << "- normal query MIME::Types[\"text/html\"] -> #{sample.content_type} (encoding #{sample.encoding}): OK"

puts report.join("\n")
File.write(File.join(ROOT, "report.md"), report.join("\n") + "\n")
