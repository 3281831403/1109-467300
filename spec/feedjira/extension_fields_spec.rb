# frozen_string_literal: true

require "spec_helper"

RSpec.describe Feedjira::ExtensionFields do
  let(:xml) { sample_atom_interleaved_ratings }
  let(:entry_xml) do
    '<entry xmlns="http://www.w3.org/2005/Atom" xmlns:forensic="http://example.com/forensic">' \
      "<title>First entry</title><forensic:rating>9</forensic:rating></entry>"
  end
  let(:parser) { Feedjira::Parser::Atom }
  let(:entry_fields) { { entry: { "forensic:rating" => "score" } } }
  let(:feed_fields) { { feed: { "forensic:rating" => "score" } } }

  def declarations(value, level = nil)
    described_class.normalize(value, level)
  end

  def declaration(value, level = nil)
    declarations(value, level).first
  end

  def parse_options(options)
    parser.parse(xml, **options)
  end

  describe "declaration normalization" do
    it "ignores non declaration options" do
      expect(described_class.extract_declarations(other: true)).to eq []
    end

    it "ignores boolean declaration switches" do
      expect(described_class.extract_declarations(entry: true)).to eq []
    end

    it "accepts a direct single declaration hash" do
      expect(described_class.extract_declarations(tag: "a:b", as: "x", level: "feed"))
        .to eq([described_class::Declaration.new(
                  tag: "a:b", output: "x", level: :feed, namespace: nil
                )])
    end

    it "returns nothing for values that are not declarations" do
      expect(declarations(12)).to eq []
      expect(declarations([])).to eq []
      expect(declarations({})).to eq []
    end

    it "normalizes a list of declaration hashes" do
      result = declarations([{ tag: "a:b", as: "x" }, { tag: "a:c", as: "y" }], :feed)

      expect(result.map(&:output)).to eq %w[x y]
      expect(result.map(&:level)).to eq %i[feed feed]
    end

    it "normalizes a list of declaration arrays" do
      expect(declarations([["a:b", "x", "feed"]]).first.output).to eq "x"
    end

    it "treats a short scalar list as one declaration and supports an explicit level" do
      expect(declarations(%w[feed a:b x]).first.level).to eq :feed
      expect(declarations(%w[a:b feed x]).first.level).to eq :feed
      expect(declarations(%w[feed a:b x]).first.output).to eq "x"
    end

    it "normalizes array values for a keyed declaration" do
      expect(declaration({ "score" => %w[a:b entry] }).output).to eq "score"
      expect(declaration({ "score" => %w[entry a:b] }).output).to eq "score"
      expect(declaration({ "score" => [] }).output).to eq "score"
    end

    it "ignores unsupported keyed values" do
      expect(declarations({ "score" => 12 })).to eq []
    end

    it "normalizes a level nested inside a key" do
      result = declaration({ score: { entry: "a:b" } })

      expect([result.tag, result.output, result.level]).to eq ["a:b", "score", :entry]
    end

    it "normalizes a tag nested inside an output key" do
      result = declaration({ score: { "a:b" => "feed" } })

      expect([result.tag, result.output, result.level]).to eq ["a:b", "score", :feed]
      expect(declaration({ score: { "a:b" => "other" } }).output).to eq "a:b"
    end

    it "normalizes a declaration hash nested under an output key" do
      result = declaration({ score: { element: "a:b", level: "feed" } })

      expect([result.tag, result.output, result.level]).to eq ["a:b", "score", :feed]
    end

    it "normalizes an output-level hash" do
      results = declarations({ "a:b" => { "x" => "feed", "y" => "entry" } })

      expect(results.map { |item| [item.output, item.level] }).to eq [[ "x", :feed ], [ "y", :entry ]]
    end

    it "treats unknown keyed hashes as declaration attributes on the key tag" do
      result = declaration({ "a:b" => { custom: "value" } })

      expect([result.tag, result.output]).to eq ["a:b", "a:b"]
    end

    it "supports flags for feed or entry level" do
      expect(declaration({ tag: "a:b", as: "x", feed: true }).level).to eq :feed
      expect(declaration({ tag: "a:b", as: "x", entry: true }).level).to eq :entry
    end

    it "supports namespace and output aliases in a declaration hash" do
      result = declaration({ tag: "rating", namespace: "urn:x", to: "score" })

      expect([result.tag, result.output, result.namespace]).to eq ["rating", "score", "urn:x"]
      expect(described_class.extract_declarations(namespace: "urn:x", as: "score")).to eq []
    end

    it "uses a default level when none is given" do
      expect(declaration({ tag: "a:b" }, :feed).level).to eq :feed
    end

    it "prefers a tag-like value over a plain output name in either direction" do
      expect(declaration({ "a:b" => "score" }).tag).to eq "a:b"
      expect(declaration({ score: "a:b" }).tag).to eq "a:b"
      expect(declaration({ score: "SCORE" }).tag).to eq "score"
    end

    it "handles a compact declaration array with no tag" do
      result = described_class.array_declaration([], :feed, "a:b")

      expect([result.tag, result.output, result.level]).to eq ["a:b", "a:b", :feed]
    end
  end

  describe "namespace resolution" do
    it "resolves a namespace URI to its document prefix" do
      result = described_class.resolve_namespaces(
        [described_class::Declaration.new(tag: "rating", output: "score",
                                          level: :entry, namespace: "http://example.com/forensic")],
        xml
      ).first

      expect(result.tag).to eq "forensic:rating"
    end

    it "leaves tags with no namespace alone" do
      result = described_class.resolve_namespaces(
        [described_class::Declaration.new(tag: "forensic:rating", output: "score", level: :entry)],
        xml
      ).first

      expect(result.tag).to eq "forensic:rating"
    end

    it "keeps a prefixed tag and resolves a Clark-notated tag to its document prefix" do
      declarations = [
        described_class::Declaration.new(tag: "forensic:rating", output: "a", level: :entry,
                                         namespace: "urn:x"),
        described_class::Declaration.new(tag: "{http://example.com/forensic}rating", output: "b",
                                         level: :entry)
      ]

      resolved = described_class.resolve_namespaces(declarations, xml)

      expect(resolved.map(&:tag)).to eq ["forensic:rating", "forensic:rating"]
    end

    it "accepts a namespace prefix as the namespace value" do
      declarations = [
        described_class::Declaration.new(tag: "rating", output: "a", level: :entry,
                                         namespace: "forensic")
      ]

      expect(described_class.resolve_namespaces(declarations, xml).first.tag).to eq "forensic:rating"
    end

    it "resolves an unknown namespace tag to its local name" do
      declarations = [
        described_class::Declaration.new(tag: "rating", output: "a", level: :entry,
                                         namespace: "urn:unknown")
      ]

      expect(described_class.resolve_namespaces(declarations, xml).first.tag).to eq "rating"
    end

    it "resolves a namespace URI through the parser entry point" do
      feed = parse_options(fields: {
                             entry: [{ namespace: "http://example.com/forensic", name: "rating",
                                       as: "score" }]
                           })

      expect(feed.entries.first.score).to eq "9"
    end
  end

  describe "interleaved parses" do
    it "keeps each parse's feed and entry declarations independent" do
      entry_parser = parser.with_fields(entry: { "forensic:rating" => "score" }).new
      feed_parser = parser.with_fields(feed: { "forensic:rating" => "score" }).new

      entry_parser.parse(xml)
      feed_parser.parse(xml)
      plain = parser.parse(xml)

      expect(entry_parser.entries.map(&:score)).to eq ["9", nil]
      expect(feed_parser.score).to eq "2"
      expect(feed_parser.entries.first).not_to respond_to(:score)
      expect(plain).not_to respond_to(:score)
      expect(plain.entries.first).not_to respond_to(:score)
      expect(plain.title).to eq "Interleaved Evidence"
    end

    it "does not pick up the other namespace's same local name" do
      feed = parse_options(entry: { "decoy:rating" => "score" })

      expect(feed.entries.map(&:score)).to eq %w[7 7]
      expect(feed.entries.first.extension(:score)).to eq "7"
    end

    it "aliases a declaration whose tag is already known to the parser" do
      feed = parse_options(entry: { "title" => "custom_title" })
      entry = feed.entries.first

      expect(entry.title).to eq "First entry"
      expect(entry.custom_title).to eq "First entry"
      expect(entry.extension?(:custom_title)).to be true
    end

    it "aliases a declaration whose tag was added globally" do
      Feedjira::Feed.add_common_feed_entry_element("wfw:commentRss", as: :comment_rss)
      feed = Feedjira.parse(sample_wfw_feed, entry: { "wfw:commentRss" => "scoped_rss" })
      entry = feed.entries.first

      expect(entry.scoped_rss).to eq "this is the new val"
      expect(entry.comment_rss).to eq "this is the new val"
      expect(entry.extension?(:scoped_rss)).to be true
    end
  end

  describe "parser scoping" do
    it "copies the preprocessing flag to the one-off class" do
      original = parser.preprocess_xml
      parser.preprocess_xml = true
      scoped = parser.with_fields(entry: { "forensic:rating" => "score" })

      expect(scoped.preprocess_xml).to be(true)
    ensure
      parser.preprocess_xml = original
    end

    it "ignores non-entry collection configs when scoping entries" do
      config = Struct.new(:accessor, :data_class).new("other", String)
      expect(described_class.entry_collection?(config)).to be false
    end

    it "keeps the declaration local to the one-off class" do
      scoped = parser.with_fields(entry: { "forensic:rating" => "score" })

      expect(scoped.new.entries).to eq []
      expect(parser.sax_config.collection_elements["entry"].first.data_class)
        .to eq Feedjira::Parser::AtomEntry
    end

    it "can parse with a declaration passed positionally" do
      feed = parser.parse(xml, entry_fields)

      expect(feed.entries.first.score).to eq "9"
    end

    it "supports a default level passed beside the declarations" do
      feed = parser.parse(xml, { "forensic:rating" => "score" }, level: "feed")

      expect(feed.score).to eq "2"
    end

    it "merges keyword declarations with a positional declaration hash" do
      feed = parser.parse(xml, feed_fields, entry_fields)

      expect(feed.score).to eq "2"
      expect(feed.entries.first.score).to eq "9"
    end

    it "supports parse_with_elements and with_elements" do
      expect(parser.parse_with_elements(xml, feed_fields).score).to eq "2"
      expect(parser.with_elements(feed_fields).new.parse(xml).score).to eq "2"
      expect(parser.with_custom_fields(entry_fields).new.parse(xml).entries.first.score).to eq "9"
    end

    it "supports a positional list of tag and output strings" do
      feed = parser.parse(xml, "forensic:rating", "score")
      feed_with_level = parser.parse(xml, "forensic:rating", "score", "feed")

      expect(feed.entries.first.score).to eq "9"
      expect(feed_with_level.score).to eq "2"
    end

    it "exposes instance predicates for declared extensions" do
      entry = parse_options(fields: entry_fields).entries.first

      expect(entry.score?).to be true
      expect(entry.has_score?).to be true
    end

    it "does not define a predicate over an existing native predicate" do
      entry = parse_options(fields: { entry: { "forensic:rating" => "title" } }).entries.first

      expect(entry.title).to eq "First entry"
      expect(entry.title?).to be true
    end

    it "works through Feedjira.parse" do
      feed = Feedjira.parse(xml, fields: entry_fields)

      expect(feed.entries.first.score).to eq "9"
    end

    it "forwards plain parser options through Feedjira.parse" do
      feed = Feedjira.parse(xml, parser: parser)

      expect(feed.title).to eq "Interleaved Evidence"
    end

    it "parses an entry fragment directly with a one-off declaration" do
      entry = Feedjira::Parser::AtomEntry.parse(entry_xml, fields: { "forensic:rating" => "score" })
      plain = Feedjira::Parser::AtomEntry.parse(entry_xml)
      positional = Feedjira::Parser::AtomEntry.parse(entry_xml, "forensic:rating", "score")

      expect(entry.title).to eq "First entry"
      expect(entry.score).to eq "9"
      expect(positional.score).to eq "9"
      expect(plain).not_to respond_to(:score)
      expect(Feedjira::Parser::AtomEntry.declaration_arg?(:anything)).to be true
      expect(Feedjira::Parser::AtomEntry.declaration_arg?(nil)).to be false
    end
  end

  describe "result values" do
    let(:feed) { parse_options(fields: entry_fields.merge(feed_fields)) }
    let(:entry) { feed.entries.first }

    it "reports whether any extension was parsed" do
      expect(feed.extensions?).to be true
      expect(feed.entries.last.extensions?).to be false
    end

    it "fetches an extension and raises when it is absent" do
      expect(entry.extension_value!(:score)).to eq "9"
      expect { feed.entries.last.extension_value!(:score) }
        .to raise_error(KeyError)
    end

    it "falls back from an existing attribute to the extension in hash syntax" do
      expect(entry[:title]).to eq "First entry"
      expect(entry[:score]).to eq "9"
      expect(entry["score"]).to eq "9"
    end

    it "reports the names of parsed extensions" do
      expect(entry.extension_names).to eq [:score]
      expect(feed.entries.last.extension_names).to eq []
    end

    it "writes hash syntax into attributes" do
      entry[:score] = "changed"
      entry["author"] = "someone"

      expect(entry.score).to eq "changed"
      expect(entry.author).to eq "someone"
    end
  end

  describe Feedjira::ExtensionHash do
    subject(:hash) { described_class.new }

    it "constructs from a hash" do
      expect(described_class[{ a: 1 }].to_h).to eq(a: 1)
    end

    it "constructs from key value pairs" do
      expect(described_class[:a, 1].to_h).to eq(a: 1)
      expect(described_class[].to_h).to eq({})
      expect(described_class[[]].to_h).to eq({})
      expect(described_class[[]].send(:pair_entries, [])).to eq []
      expect(described_class[[]].send(:pair_entries, [%w[a 1]])).to eq [%w[a 1]]
      expect(described_class[[]].send(:pair_entries, %w[a 1]).to_a).to eq [%w[a 1]]
    end

    it "merges several hashes" do
      expect(hash.update({ a: 1 }, { b: 2 }).to_h).to eq(a: 1, b: 2)
    end

    it "merges a hash-like object and a pair list" do
      hash.merge!([["a", 1]])
      hash.update([%w[b 2]])

      expect(hash.to_h).to eq(a: 1, b: "2")
    end

    it "merges without changing the receiver" do
      hash[:a] = 1

      expect(hash.merge(b: 2).to_h).to eq(a: 1, b: 2)
      expect(hash.to_h).to eq(a: 1)
    end

    it "normalizes string and symbol keys" do
      hash["a"] = 1

      expect(hash[:a]).to eq 1
      expect(hash.fetch("a")).to eq 1
      expect(hash.key?("a")).to be true
      expect(hash["b"]).to be_nil
    end

    it "supports read and delete helpers with string keys" do
      hash[:a] = 1
      hash[:b] = 2

      expect(hash.dig("a")).to eq 1
      expect(hash.values_at("a", :b)).to eq [1, 2]
      expect(hash.delete("a")).to eq 1
      expect(hash.to_h).to eq(b: 2)
    end

    it "slices with normalized keys" do
      hash[:a] = 1
      hash[:b] = 2

      expect(hash.slice("a").to_h).to eq(a: 1)
    end

    it "can hold extension values for a parser result" do
      result = parser.parse(xml, fields: entry_fields.merge(feed_fields))

      expect(result.entries.first.extensions).to eq(score: "9")
      expect(result.extensions).to eq(score: "2")
    end

    it "exposes extension lookup without a parser declaration list" do
      result = Object.new
      result.extend(Feedjira::ExtensionValues)

      expect(result[:missing]).to be_nil
    end
  end
end
