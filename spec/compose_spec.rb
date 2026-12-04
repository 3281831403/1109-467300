require 'rspec'
require File.expand_path(File.join(File.dirname(__FILE__), '..', 'lib', 'diffy'))

describe Diffy::Compose do
  def doc(text, items, precedes = {})
    Diffy::Compose.document(text, :items => items, :precedes => precedes)
  end

  describe "merging a shelf move with a line edit" do
    let(:base) do
      doc("A 10.00\nA 10.00\nB 20.00\nB 20.00\n",
          "A" => { :range => 1..2, :shelf => "east" },
          "B" => { :range => 3..4, :shelf => "east" })
    end

    # Inventory moved the whole A block from east to north.
    let(:inventory) do
      doc("B 20.00\nB 20.00\nA 10.00\nA 10.00\n",
          "A" => { :range => 3..4, :shelf => "north" },
          "B" => { :range => 1..2, :shelf => "east" })
    end

    # Pricing kept A in place and only changed the first A line.
    let(:pricing) do
      doc("A 11.00\nA 10.00\nB 20.00\nB 20.00\n",
          "A" => { :range => 1..2, :shelf => "east" },
          "B" => { :range => 3..4, :shelf => "east" })
    end

    it "puts A on the north shelf with the new price and leaves B alone" do
      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text).to eq <<~TEXT
        A 11.00
        A 10.00
        B 20.00
        B 20.00
      TEXT
      expect(compose.report[:order]).to eq ["A", "B"]
      expect(compose.pending).to be_empty
    end

    it "records the adopted revision for each changed output line" do
      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      item = compose.items.find { |entry| entry[:id] == "A" }
      expect(item[:shelf]).to eq "north"
      expect(item[:changed_lines]).to eq [{
        :output_offset => 1,
        :item_offset => 0,
        :base_lines => [1],
        :sources => ["pricing"],
        :text => "A 11.00",
      }]
    end

    it "still exposes the ordinary line-by-line diff" do
      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      lines = compose.diff.to_a
      expect(lines).to include("-A 10.00\n")
      expect(lines).to include("+A 11.00\n")
    end
  end

  describe "mutually exclusive moves" do
    let(:base) do
      doc("A 10\nA 10\nB 20\nB 20\n",
          "A" => { :range => 1..2, :shelf => "east" },
          "B" => { :range => 3..4, :shelf => "east" })
    end

    it "keeps both destinations for review instead of picking one" do
      inventory = doc("B 20\nB 20\nA 10\nA 10\n",
                      "A" => { :range => 3..4, :shelf => "north" },
                      "B" => { :range => 1..2, :shelf => "east" })
      pricing = doc("A 10\nA 10\nB 20\nB 20\n",
                    "A" => { :range => 1..2, :shelf => "west" },
                    "B" => { :range => 3..4, :shelf => "east" })

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      conflict = compose.pending.find { |entry| entry[:kind] == :move }
      expect(conflict[:materials]).to eq ["A"]
      expect(conflict[:candidates].map { |candidate| candidate[:position][:shelf] })
        .to contain_exactly("north", "west")
      expect(compose.composed_text).to eq "A 10\nA 10\nB 20\nB 20\n"
    end
  end

  describe "same original line changed independently" do
    let(:base) do
      doc("A 10\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
    end

    it "merges one edit per adjacent line" do
      inventory = doc("A 10\nA 11\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
      pricing = doc("A 12\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text).to eq "A 12\nA 11\nB 20\nB 20\n"
      expect(compose.items.find { |entry| entry[:id] == "A" }[:changed_lines])
        .to eq [
          { :output_offset => 1, :item_offset => 0, :base_lines => [1], :sources => ["pricing"], :text => "A 12" },
          { :output_offset => 2, :item_offset => 1, :base_lines => [2], :sources => ["inventory"], :text => "A 11" },
        ]
    end

    it "writes a shared identical result only once" do
      inventory = doc("A 13\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
      pricing = doc("A 13\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text).to eq "A 13\nA 10\nB 20\nB 20\n"
      expect(compose.items.find { |entry| entry[:id] == "A" }[:changed_lines]).to be_empty
    end
  end

  describe "inserting before the same original material" do
    let(:base) do
      doc("A 10\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
    end

    it "follows the registered predecessor relation, not physical line order" do
      inventory = doc("N1 30\nN2 31\nA 10\nA 10\nB 20\nB 20\n",
                      { "N1" => { :range => 1..1, :before => "A" },
                        "N2" => { :range => 2..2, :before => "A" },
                        "A" => 3..4, "B" => 5..6 },
                      { "N1" => "N2" })
      pricing = doc("N2 31\nN1 30\nA 10\nA 10\nB 20\nB 20\n",
                    { "N2" => { :range => 1..1, :before => "A" },
                      "N1" => { :range => 2..2, :before => "A" },
                      "A" => 3..4, "B" => 5..6 },
                    { "N1" => "N2" })

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text.lines.first(3))
        .to eq ["N1 30\n", "N2 31\n", "A 10\n"]
      expect(compose.pending).to be_empty
    end

    it "reports the materials involved in a cycle" do
      cycle = {
        "N1" => { :range => 1..1, :before => "A", :must_precede => "N2" },
        "N2" => { :range => 2..2, :before => "A", :must_precede => "N1" },
        "A" => 3..4, "B" => 5..6,
      }
      document = doc("N1 30\nN2 31\nA 10\nA 10\nB 20\nB 20\n", cycle)
      compose = Diffy::Compose.new(base, :inventory => document, :pricing => document)
      conflict = compose.pending.find { |entry| entry[:kind] == :cycle }
      expect(conflict[:materials]).to contain_exactly("N1", "N2")
    end
  end

  describe "identical text in different materials" do
    it "does not swap the edits by line similarity" do
      base = doc("X 10\nX 10\nY 20\nY 20\n",
                 "A" => { :range => 1..2, :shelf => "east" },
                 "B" => { :range => 3..4, :shelf => "east" })
      inventory = doc("Y 20\nY 20\nX 10\nX 10\n",
                      "A" => { :range => 3..4, :shelf => "north" },
                      "B" => { :range => 1..2, :shelf => "east" })
      pricing = doc("X 10\nX 11\nY 20\nY 20\n",
                    "A" => { :range => 1..2, :shelf => "east" },
                    "B" => { :range => 3..4, :shelf => "east" })

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text).to eq "X 10\nX 11\nY 20\nY 20\n"
      expect(compose.items.find { |entry| entry[:id] == "A" }[:shelf]).to eq "north"
      expect(compose.items.find { |entry| entry[:id] == "B" })
        .to include(:shelf => "east", :changed_lines => [])
    end

    it "keeps the edit on A when B has byte-identical lines" do
      base = doc("X 10\nX 10\nX 10\nX 10\n", "A" => 1..2, "B" => 3..4)
      inventory = doc("X 10\nX 10\nX 10\nX 10\n", "A" => 1..2, "B" => 3..4)
      pricing = doc("X 10\nX 11\nX 10\nX 10\n", "A" => 1..2, "B" => 3..4)

      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.composed_text).to eq "X 10\nX 11\nX 10\nX 10\n"
      expect(compose.items.find { |entry| entry[:id] == "A" }[:changed_lines].first)
        .to include(:base_lines => [2], :sources => ["pricing"])
      expect(compose.items.find { |entry| entry[:id] == "B" }[:changed_lines]).to be_empty
    end
  end

  describe "deletions" do
    let(:base) do
      doc("A 10\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
    end

    it "drops a material deleted by both lists" do
      document = doc("A 10\nA 10\n", "A" => 1..2, "B" => { :deleted => true })
      compose = Diffy::Compose.new(base, :inventory => document, :pricing => document)
      expect(compose.composed_text).to eq "A 10\nA 10\n"
      expect(compose.pending).to be_empty
    end

    it "flags a deletion made by only one list" do
      kept = doc("A 10\nA 10\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
      deleted = doc("A 10\nA 10\n", "A" => 1..2, "B" => { :deleted => true })
      compose = Diffy::Compose.new(base, :inventory => kept, :pricing => deleted)
      expect(compose.pending.map { |entry| entry[:kind] }).to include(:deletion)
      expect(compose.composed_text).to eq "A 10\nA 10\nB 20\nB 20\n"
    end

    it "reports a line deletion that competes with an edit of the same line" do
      inventory = doc("A 10\nB 20\nB 20\n", "A" => 1..1, "B" => 2..3)
      pricing = doc("A 10\nA 11\nB 20\nB 20\n", "A" => 1..2, "B" => 3..4)
      compose = Diffy::Compose.new(base, :inventory => inventory, :pricing => pricing)
      expect(compose.pending.map { |entry| entry[:kind] }).to include(:line)
      expect(compose.pending.find { |entry| entry[:kind] == :line }[:materials]).to eq ["A"]
    end
  end

  describe "input validation" do
    it "requires non-overlapping physical ranges" do
      expect do
        doc("A 10\nB 20\n", "A" => 1..2, "B" => 1..1)
      end.to raise_error(ArgumentError, /overlap/)
    end

    it "rejects ranges past the end of the document" do
      expect do
        doc("A 10\n", "A" => 1..2)
      end.to raise_error(ArgumentError, /invalid physical range/)
    end
  end
end
