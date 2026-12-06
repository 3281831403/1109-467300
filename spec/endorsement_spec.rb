# coding: utf-8
require 'spec_helper'

include TablePrint

describe Endorsement do
  let(:columns) do
    [
      {:name => "parent", :fixed_width => 6},
      {:name => "code",   :fixed_width => 4},
      {:name => "tail",   :fixed_width => 4}
    ]
  end

  let(:ledger) do
    Ledger.from_descriptors([
      {:item_id => "A", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "A", "tail" => "a1"},
       :parent_columns => ["parent"]},
      {:item_id => "B", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "B", "tail" => "b2"},
       :parent_columns => ["parent"]},
      {:item_id => "C", :parent_id => "P",
       :cells => {"parent" => "P", "code" => "C", "tail" => "c3"},
       :parent_columns => ["parent"]}
    ], columns)
  end

  let(:layout) { ledger.paginate([1], :capacity => 10, :master_pages => {"P" => 1}) }

  describe "position" do
    it "passes when the item stays on the signed page and line" do
      endorsement = Endorsement.position("B", :page => 2, :line => 1)
      endorsement.check(layout).should be_nil
    end

    it "reports the new position when the item moved" do
      endorsement = Endorsement.position("B", :page => 5, :line => 9)
      conflict = endorsement.check(layout)

      conflict[:code].should == :locked_position
      conflict[:expected].should == [5, 9]
      conflict[:actual].should == [2, 1]
    end
  end

  describe "label position" do
    it "accepts any repeated occurrence of the parent label" do
      endorsement = Endorsement.label_position("P", :page => 2, :line => 1)
      endorsement.check(layout).should be_nil
    end

    it "fails when no occurrence sits on the signed spot" do
      endorsement = Endorsement.label_position("P", :page => 3, :line => 4)
      conflict = endorsement.check(layout)

      conflict[:code].should == :locked_label_position
      conflict[:actual].should == [[1, 1], [2, 1]]
    end
  end

  describe "value" do
    it "locks the raw cell value even if the printed cell is padded" do
      Endorsement.value("B", "code", "B").check(layout).should be_nil
      conflict = Endorsement.value("B", "code", "Z").check(layout)
      conflict[:code].should == :locked_value
      conflict[:actual].should == "B"
    end

    it "keeps the parent value despite the back-pointer annotation" do
      endorsement = Endorsement.label_value("P", "parent", "P")
      endorsement.check(layout).should be_nil
    end
  end

  describe "byte start" do
    it "passes when the UTF-8 byte start of the column is unchanged" do
      endorsement = Endorsement.byte_start("B", "tail", 17)
      endorsement.check(layout).should be_nil
    end

    it "reports expected and actual byte plus the shared display width" do
      endorsement = Endorsement.byte_start("B", "tail", 18)
      conflict = endorsement.check(layout)

      conflict[:code].should == :locked_byte_start
      conflict[:expected_byte].should == 18
      conflict[:actual_byte].should == 17
      conflict[:display_width].should == 4
    end
  end
end
