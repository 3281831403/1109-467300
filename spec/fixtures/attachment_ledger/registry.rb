# frozen_string_literal: true

require "json"
require "tmpdir"

module AttachmentLedgerFixtures
  KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

  module_function

  def signed(payload)
    payload.merge("signature" => Feedjira::AttachmentLedger::Signature.sign(KEY, payload))
  end

  def release(id, **attributes)
    signed({ "id" => id }.merge(stringify(attributes)))
  end

  def evidence(id, page_id, key, release_id, note: nil)
    signed({ "id" => id, "page_id" => page_id, "key" => key,
             "release_id" => release_id, "note" => note })
  end

  def handoff(id, refs, note: nil)
    occurrences = refs.map { |page_id, key| { "page_id" => page_id, "key" => key } }
    signed({ "id" => id, "occurrences" => occurrences, "note" => note })
  end

  def page(id, attachments, distinct: [], declares: nil)
    material = { "id" => id, "distinct" => distinct, "attachments" => attachments }
    material["declares"] = declares unless declares.nil?
    material
  end

  def observation(key, fields = {})
    { "id" => key, "key" => key, "fields" => fields }
  end

  def candidates(page_id, key, release_ids)
    { "page_id" => page_id, "key" => key, "release_ids" => release_ids }
  end

  def write(dir, releases: [], pages: [], evidence: [], handoffs: [], candidates: [])
    File.write(File.join(dir, "key"), KEY)
    { "releases" => releases, "pages" => pages, "evidence" => evidence,
      "handoffs" => handoffs, "candidates" => candidates }.each do |name, entries|
      File.write(File.join(dir, "#{name}.json"), JSON.pretty_generate(entries))
    end
    dir
  end

  def with_ledger(**materials)
    Dir.mktmpdir("attachment-ledger") do |dir|
      write(dir, **materials)
      yield Feedjira::AttachmentLedger.load(dir)
    end
  end

  def stringify(hash)
    hash.transform_keys(&:to_s)
  end
end
