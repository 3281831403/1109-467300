require "spec_helper"

describe Dotenv::Ledger do
  subject(:ledger) do
    described_class.new({"HOST" => "west", "TOKEN" => "live"}, baseline: {"PATH" => "/bin"})
  end

  def accept(name, values, **options)
    ledger.accept(name, values, **options)
  end

  describe "effective ordering" do
    it "starts with the formal mapping" do
      expect(ledger.mapping).to eq("HOST" => "west", "TOKEN" => "live")
    end

    it "applies accepted sheets in acceptance order" do
      accept "A", {"HOST" => "a"}
      accept "B", {"HOST" => "b"}

      expect(ledger["HOST"]).to eq("b")
      expect(ledger.source("HOST")).to eq("B")
      expect(ledger.sheets.map(&:name)).to eq(%w[A B])
    end

    it "rejects a duplicate sheet name" do
      accept "A", {"HOST" => "a"}

      expect { accept "A", {"HOST" => "b"} }.to raise_error(Dotenv::Ledger::DuplicateSheet)
      expect(ledger["HOST"]).to eq("a")
    end

    it "rejects withdrawing an unknown sheet" do
      expect { ledger.withdraw("missing") }.to raise_error(Dotenv::Ledger::UnknownSheet)
    end
  end

  describe "references" do
    it "resolves a reference against the effective declaration" do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}

      expect(ledger["URL"]).to eq("east")
    end

    it "resolves brace and bare references in the same way" do
      accept "A", {"ONE" => "${HOST}", "TWO" => "$HOST"}

      expect(ledger["ONE"]).to eq("west")
      expect(ledger["TWO"]).to eq("west")
    end

    it "re-resolves after a lower reference source changes" do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}
      ledger.withdraw("B")

      expect(ledger["URL"]).to eq("west")
    end

    it "re-resolves a chain when a referenced key is withdrawn" do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}
      accept "C", {"COPY" => "$URL"}
      ledger.withdraw("B")

      expect(ledger["URL"]).to eq("west")
      expect(ledger["COPY"]).to eq("west")
      expect(ledger["TOKEN"]).to eq("live")
    end

    it "exposes the reference chain" do
      accept "A", {"URL" => "$HOST"}
      accept "C", {"COPY" => "$URL"}

      expect(ledger.chain("URL").to_a).to eq(%w[HOST])
      expect(ledger.chain("COPY").to_a).to eq(%w[URL HOST])
      expect(ledger.chain("HOST")).to be_empty
    end

    it "keeps a reference chain available for a deleted key" do
      accept "C", {"TOKEN" => Dotenv::Ledger::DELETE}
      expect(ledger.chain("TOKEN").to_a).to eq([])
    end

    it "treats unknown references as empty strings" do
      accept "A", {"URL" => "http://${NOWHERE}/"}

      expect(ledger["URL"]).to eq("http:///")
    end

    it "keeps escaped and shell-command dollars literal" do
      accept "A", {"URL" => 'http://$HOST/$(echo x)', "ESC" => '\$HOST'}

      expect(ledger["URL"]).to eq("http://west/$(echo x)")
      expect(ledger["ESC"]).to eq("$HOST")
    end

    it "does not expand single-quoted values" do
      accept "A", {"URL" => "'$HOST'"}

      expect(ledger["URL"]).to eq("$HOST")
    end
  end

  describe "empty and deleted values" do
    it "treats an empty string as a real value" do
      accept "A", {"HOST" => ""}

      expect(ledger.key?("HOST")).to be(true)
      expect(ledger["HOST"]).to eq("")
      expect(ledger.previous_changes).to eq("HOST" => "")
    end

    it "treats nil as a deletion that masks the lower layer" do
      accept "A", {"TOKEN" => nil}

      expect(ledger.key?("TOKEN")).to be(false)
      expect(ledger.deleted?("TOKEN")).to be(true)
      expect(ledger.sources["TOKEN"]).to eq("A")
    end

    it "uses the DELETE sentinel for masking" do
      accept "A", {"TOKEN" => described_class::DELETE}

      expect(ledger["TOKEN"]).to be_nil
      expect(ledger.deleted?("TOKEN")).to be(true)
    end

    it "restores the lower value when a deleting sheet is withdrawn" do
      accept "A", {"TOKEN" => nil}
      ledger.withdraw("A")

      expect(ledger["TOKEN"]).to eq("live")
    end
  end

  describe "the trial scenario from the brief" do
    before do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}
      accept "C", {"COPY" => "${URL}", "TOKEN" => Dotenv::Ledger::DELETE}
    end

    it "uses east while B is effective" do
      expect(ledger["HOST"]).to eq("east")
      expect(ledger["URL"]).to eq("east")
      expect(ledger["COPY"]).to eq("east")
      expect(ledger).not_to have_key("TOKEN")
    end

    it "moves both references back to west after withdrawing B" do
      ledger.withdraw("B")

      expect(ledger["URL"]).to eq("west")
      expect(ledger["COPY"]).to eq("west")
      expect(ledger.source("HOST")).to eq("formal")
    end

    it "re-resolves both references after a formal HOST publish" do
      ledger.withdraw("B")
      ledger.replace_formal({"HOST" => "north", "TOKEN" => "live"})

      expect(ledger["URL"]).to eq("north")
      expect(ledger["COPY"]).to eq("north")
      expect(ledger).not_to have_key("TOKEN")
    end
  end

  describe "reference cycles" do
    before do
      accept "A", {"URL" => "$HOST"}
      accept "C", {"COPY" => "$URL", "TOKEN" => Dotenv::Ledger::DELETE}
      ledger.replace_formal({"HOST" => "north", "TOKEN" => "live"})
    end

    it "rejects a sheet that closes a cycle" do
      version = ledger.current

      expect do
        accept "D", {"HOST" => "${COPY}"}
      end.to raise_error(Dotenv::Ledger::CircularReference, /HOST -> COPY -> URL -> HOST/)

      expect(ledger.current).to equal(version)
      expect(ledger.sheets.map(&:name)).to eq(%w[A C])
      expect(ledger["HOST"]).to eq("north")
      expect(ledger["COPY"]).to eq("north")
    end

    it "keeps the accepted deletion and its sources after a rejected sheet" do
      expect do
        accept "D", {"HOST" => "$COPY"}
      end.to raise_error(Dotenv::Ledger::CircularReference)

      expect(ledger.deleted?("TOKEN")).to be(true)
      expect(ledger.sources["TOKEN"]).to eq("C")
      expect(ledger.sources["COPY"]).to eq("C")
      expect(ledger.sources["URL"]).to eq("A")
    end

    it "rejects a direct self reference" do
      expect { accept "D", {"HOST" => "$HOST"} }.to raise_error(Dotenv::Ledger::CircularReference)
    end

    it "does not append a version for a rejected sheet" do
      count = ledger.versions.length

      expect { accept "D", {"HOST" => "$COPY"} }.to raise_error(Dotenv::Ledger::CircularReference)

      expect(ledger.versions.length).to eq(count)
    end
  end

  describe "source tracking" do
    it "moves back to the formal source after withdrawing a same-value sheet" do
      accept "E", {"HOST" => "north"}
      expect(ledger.source("HOST")).to eq("E")

      ledger.withdraw("E")

      expect(ledger["HOST"]).to eq("north")
      expect(ledger.source("HOST")).to eq("formal")
    end

    it "reports sources for every effective key" do
      accept "A", {"URL" => "$HOST"}

      expect(ledger.sources).to eq(
        "HOST" => "formal",
        "TOKEN" => "formal",
        "URL" => "A"
      )
    end
  end

  describe "sheet replacement" do
    it "replaces a sheet in place without changing the order" do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}

      ledger.replace_sheet("A", {"URL" => "https://$HOST"})

      expect(ledger.sheets.map(&:name)).to eq(%w[A B])
      expect(ledger["URL"]).to eq("https://east")
    end

    it "only evaluates the replaced keys and dependents" do
      accept "A", {"URL" => "$HOST"}
      accept "X", {"UNRELATED" => "1", "ANOTHER" => "2"}
      accept "B", {"HOST" => "east"}

      version = ledger.replace_sheet("X", {"UNRELATED" => "3", "ANOTHER" => "2"})

      expect(version.evaluated_keys).to eq(["UNRELATED"])
      expect(ledger["ANOTHER"]).to eq("2")
      expect(ledger["URL"]).to eq("east")
    end

    it "evaluates dependents of a replaced key" do
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}

      version = ledger.replace_sheet("B", {"HOST" => "south"})

      expect(version.evaluated_keys).to eq(%w[HOST URL])
      expect(ledger["URL"]).to eq("south")
    end
  end

  describe "version history" do
    it "returns a version for each committed state" do
      accept "A", {"URL" => "$HOST"}
      ledger.withdraw("A")
      ledger.replace_formal({"HOST" => "north", "TOKEN" => "live"})

      expect(ledger.versions.length).to eq(4)
      expect(ledger.versions.map(&:id)).to eq([1, 2, 3, 4])
    end

    it "can query a previous version's mapping and chains" do
      first = ledger.current
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}

      expect(first["HOST"]).to eq("west")
      expect(first).not_to have_key("URL")
      expect(first.refs).to eq("HOST" => [], "TOKEN" => [])
      expect(ledger.version_at(1)).to equal(first)
    end

    it "returns the value-level increment from the previous version" do
      accept "A", {"URL" => "$HOST"}
      version = accept "B", {"HOST" => "east"}

      expect(version.previous_changes).to eq("HOST" => "east", "URL" => "east")
      expect(ledger.previous_changes).to eq("HOST" => "east", "URL" => "east")
    end

    it "compares two committed versions" do
      first = ledger.current
      accept "A", {"URL" => "$HOST"}

      expect(ledger.changes_since(first)).to eq("URL" => "west")
    end

    it "is immutable" do
      accept "A", {"URL" => "$HOST"}
      version = ledger.current

      expect(version.mapping).to be_frozen
      expect(version.refs).not_to be_frozen
      expect { version.mapping["NEW"] = "x" }.to raise_error(FrozenError)
    end
  end

  describe "child process environment" do
    before do
      accept "A", {"URL" => "$HOST"}
      accept "C", {"COPY" => "$URL", "TOKEN" => Dotenv::Ledger::DELETE}
    end

    it "does not write to the parent ENV" do
      before_env = ENV.to_h
      ledger.child_env
      ledger.child_env

      expect(ENV.to_h).to eq(before_env)
    end

    it "returns the inherited environment plus effective values and removals" do
      child, changes = ledger.child_env

      expect(child).to eq("PATH" => "/bin", "HOST" => "west", "URL" => "west", "COPY" => "west")
      expect(changes).to eq("HOST" => "west", "URL" => "west", "COPY" => "west")
      expect(child.changes).to eq(changes)
    end

    it "accepts an explicit child baseline" do
      child, changes = ledger.child_env("TOKEN" => "stale", "PATH" => "/bin")

      expect(child).to eq("PATH" => "/bin", "HOST" => "west", "URL" => "west", "COPY" => "west")
      expect(changes).to eq("HOST" => "west", "URL" => "west", "COPY" => "west")
    end

    it "produces no changes for a baseline that already matches" do
      expect(ledger.changes(ledger.child_env)).to eq({})
    end
  end

  describe "compatibility" do
    it "does not change ordinary dotenv loading" do
      Dir.mktmpdir do |dir|
        path = File.join(dir, ".env")
        File.write(path, "FOO=test\nBAR=$FOO\n")
        ENV.delete("FOO")
        ENV.delete("BAR")

        expect(Dotenv.load(path)).to eq("FOO" => "test", "BAR" => "test")
        expect(ENV["FOO"]).to eq("test")
        expect(ENV["BAR"]).to eq("test")
      end
    end

    it "keeps parser substitution unchanged" do
      expect(Dotenv::Parser.call("FOO=test\nBAR=$FOO")).to eq("FOO" => "test", "BAR" => "test")
      expect(Dotenv::Parser.call("BAR='$FOO'")).to eq("BAR" => "$FOO")
    end

    it "produces the same mapping and increments for two ledgers with the same order" do
      build = lambda do
        ledger = described_class.new({"HOST" => "west", "TOKEN" => "live"})
        ledger.accept("A", {"URL" => "$HOST"})
        ledger.accept("B", {"HOST" => "east"})
        ledger.accept("C", {"COPY" => "$URL", "TOKEN" => described_class::DELETE})
        ledger.withdraw("B")
        ledger.replace_formal({"HOST" => "north", "TOKEN" => "live"})
        ledger
      end

      one = build.call
      two = build.call

      expect(one.mapping).to eq(two.mapping)
      expect(one.history.map(&:previous_changes)).to eq(two.history.map(&:previous_changes))
      expect(one.refs).to eq(two.refs)
    end

    it "does not emit parent ENV writes when publishing or withdrawing" do
      before_env = ENV.to_h
      accept "A", {"URL" => "$HOST"}
      accept "B", {"HOST" => "east"}
      ledger.withdraw("B")
      ledger.replace_formal({"HOST" => "north", "TOKEN" => "live"})

      expect(ENV.to_h).to eq(before_env)
    end
  end

  describe "inputs" do
    it "accepts symbol keys" do
      ledger = described_class.new({"HOST" => "west"})
      ledger.accept(:A, {URL: "$HOST"})

      expect(ledger["URL"]).to eq("west")
    end

    it "accepts a Sheet object" do
      sheet = described_class::Sheet.new("A", {"URL" => "$HOST"})
      ledger.accept(sheet)

      expect(ledger.sheets.map(&:name)).to eq(["A"])
    end

    it "accepts several sheets in order" do
      ledger.accept_all([["A", {"URL" => "$HOST"}], ["B", {"HOST" => "east"}]])

      expect(ledger["URL"]).to eq("east")
      expect(ledger.sheets.map(&:name)).to eq(%w[A B])
    end

    it "rejects invalid sheet values" do
      expect { ledger.accept("A", nil) }.to raise_error(Dotenv::Ledger::InvalidSheet)
      expect { ledger.accept("A", {"URL" => "$HOST"}, 1) }.to raise_error(ArgumentError, /wrong number of arguments/)
    end
  end
end
