# coding: utf-8
require 'spec_helper'

include TablePrint

describe Ledger do
  let(:columns) do
    [
      {:name => "parent", :fixed_width => 6},
      {:name => "code",   :fixed_width => 4},
      {:name => "tail",   :fixed_width => 4}
    ]
  end

  let(:descriptors) do
    [
      {:item_id => "A", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "A", "tail" => "a1"},
       :parent_columns => ["parent"]},
      {:item_id => "B", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "B", "tail" => "b2"},
       :parent_columns => ["parent"]},
      {:item_id => "C", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "C", "tail" => "c3"},
       :parent_columns => ["parent"]}
    ]
  end

  let(:ledger) { Ledger.from_descriptors(descriptors, columns) }

  describe "#render_with_spans" do
    it "pads cells with the real FixedWidthFormatter and reports 1-based byte spans" do
      line = ledger.lines.first
      line.shows_parent_label = true
      line.master_segment = true
      rendered, spans = ledger.render_with_spans(line)

      rendered.should == "P      | A    | a1  "
      spans["parent"].should == [1, 6]
      spans["code"].should == [10, 4]
      spans["tail"].should == [17, 4]
    end

    it "counts multibyte display cells while reporting raw UTF-8 byte starts" do
      Config.multibyte = true
      han_ledger = Ledger.from_descriptors([
        {:item_id => "R1", :cells => {"code" => "汉  ", "tail" => "X1"}}
      ], [{:name => "code", :fixed_width => 4}, {:name => "tail", :fixed_width => 4}])

      line = han_ledger.lines.first
      rendered, spans = han_ledger.render_with_spans(line)

      "汉  ".bytesize.should == 5
      rendered.should == "汉   | X1  "
      spans["code"].should == [1, 5]
      spans["tail"].should == [9, 4]
    ensure
      Config.multibyte = false
    end
  end

  describe "#paginate" do
    it "numbers pages and per-page data lines independently of the header" do
      layout = ledger.paginate([], :capacity => 2)

      layout.page_count.should == 2
      layout.position_of("A").should == [1, 1]
      layout.position_of("B").should == [1, 2]
      layout.position_of("C").should == [2, 1]
    end

    it "starts numbering at start_page and honours the remaining room" do
      layout = ledger.paginate([], :capacity => 2, :initial_fill => 1, :start_page => 2)

      layout.position_of("A").should == [2, 1]
      layout.position_of("B").should == [3, 1]
      layout.position_of("C").should == [3, 2]
      layout.pages.first.number.should == 2
    end

    it "cuts new pages at approved break indices" do
      layout = ledger.paginate([1], :capacity => 10)

      layout.position_of("A").should == [1, 1]
      layout.position_of("B").should == [2, 1]
      layout.position_of("C").should == [2, 2]
    end

    it "lets a segment flow onto additional pages without an approved break" do
      layout = ledger.paginate([], :capacity => 2, :initial_fill => 1)

      layout.position_of("A").should == [1, 1]
      layout.position_of("B").should == [2, 1]
      layout.position_of("C").should == [2, 2]
    end

    it "prints the parent label only once per page segment and blanks continuations" do
      layout = ledger.paginate([], :capacity => 2)

      page1 = layout.rendered_page(1)
      page2 = layout.rendered_page(2)
      page1.should include("P      | A")
      page1.should include("       | B")
      page2.should match(/P\S* \| C/)
    end

    it "points repeated parent labels back at the pinned master page" do
      layout = ledger.paginate([], :capacity => 2, :master_pages => {"P" => 1})
      page2 = layout.rendered_page(2)

      page2.should include("P->p1  | C")
      layout.label_positions("P").should == [[1, 1], [2, 1]]
    end

    it "falls back to the first occurrence when the pinned page no longer holds the group" do
      layout = ledger.paginate([1], :capacity => 10, :master_pages => {"P" => 9})
      page1 = layout.rendered_page(1)
      page2 = layout.rendered_page(2)

      page1.should include("P      | A")
      page2.should include("P->p1  | B")
      layout.label_positions("P").should == [[1, 1], [2, 1]]
    end
  end

  describe "#with_widths" do
    it "re-renders at the candidate shared width and moves byte starts accordingly" do
      narrow = ledger.with_widths({"parent" => 6, "code" => 4, "tail" => 4})
      wide = ledger.with_widths({"parent" => 6, "code" => 5, "tail" => 4})

      narrow.paginate([], :capacity => 10).byte_start_of("A", "tail").should == 17
      wide.paginate([], :capacity => 10).byte_start_of("A", "tail").should == 18
    end
  end

  describe ".from_data" do
    it "walks the collapsed TablePrint tree and produces the same paper as Printer" do
      data = [
        {"id" => "A", "code" => "alpha", "tail" => "a1"},
        {"id" => "B", "code" => "bravo", "tail" => "b2"}
      ]
      options = ["id", "code", "tail"]

      printed = TablePrint::Printer.new(data, options).table_print
      ledger = Ledger.from_data(data, options, "id")
      layout = ledger.paginate([], :capacity => 10)

      layout.rendered_page(1).should == printed
      ledger.lines.collect(&:item_id).should == ["A", "B"]
    end

    it "wires parent ids when nested rows survive the collapse pipeline" do
      data = [OpenStruct.new(:id => "P", :tag => "P", :children => [
        OpenStruct.new(:id => "B", :code => "bravo"),
        OpenStruct.new(:id => "C", :code => "charlie")
      ])]
      options = ["id", "tag", "children.code"]

      ledger = Ledger.from_data(data, options, "children.code")
      ledger.lines.collect(&:item_id).should == ["bravo", "charlie"]
      child = ledger.lines.detect { |line| line.item_id == "charlie" }

      child.parent_id.should == "bravo"
      child.cells["tag"].should == "P"
      child.parent_columns.should include("tag")
      child.parent_columns.should include("id")
    end
  end
end
