# coding: utf-8
require 'spec_helper'

include TablePrint

describe ReprintPlanner do
  let(:columns) do
    [
      {:name => "parent", :fixed_width => 6},
      {:name => "code",   :fixed_width => 4},
      {:name => "note",   :fixed_width => 5}
    ]
  end

  def child_line(id, code, note = "n")
    {:item_id => id, :parent_id => "P",
     :cells => {"parent" => "P", "code" => code, "note" => note},
     :parent_columns => ["parent"]}
  end

  describe "the insert-C reprint" do
    let(:baseline_ledger) do
      Ledger.from_descriptors([child_line("A", "A"), child_line("B", "B")], columns)
    end

    let(:baseline) do
      baseline_ledger.paginate([], :capacity => 2, :start_page => 2,
                               :master_pages => {"P" => 2})
    end

    let(:updated) do
      Ledger.from_descriptors([
        child_line("A", "A"),
        child_line("C", "C"),
        child_line("B", "B")
      ], columns)
    end

    let(:endorsements) do
      [
        Endorsement.label_position("P", :page => 2, :line => 1),
        Endorsement.label_value("P", "parent", "P"),
        Endorsement.position("B", :page => 2, :line => 2),
        Endorsement.value("B", "code", "B")
      ]
    end

    let(:planner) do
      ReprintPlanner.new(updated,
        :endorsements => endorsements,
        :approved_breaks => [1, 2],
        :width_options => [{"parent" => 6, "code" => 4, "note" => 5}],
        :capacity => 2,
        :start_page_options => [
          {:start_page => 1, :initial_fill => 1},
          {:start_page => 2, :initial_fill => 0}
        ],
        :master_pages => {"P" => 2},
        :preexisting_renderings => {1 => true},
        :baseline_layout => baseline)
    end

    it "finds a feasible arrangement and keeps B on the signed second line" do
      planner.feasible?.should be true
      plan = planner.selected_plan

      plan.layout.position_of("B").should == [2, 2]
      plan.layout.position_of("C").should == [2, 1]
      plan.layout.position_of("A").should == [1, 1]
    end

    it "prints P and C on the first line of page 2, with B still beneath" do
      page2 = planner.selected_plan.layout.rendered_page(2)
      data_lines = page2.split("\n")[2..3]

      data_lines.should == ["P      | C    | n    ", "       | B    | n    "]
    end

    it "points the page-1 parent label back at the original page-2 sheet" do
      page1 = planner.selected_plan.layout.rendered_page(1)

      page1.should include("P->p2  | A")
      planner.selected_plan.layout.label_positions("P").should == [[1, 1], [2, 1]]
    end

    it "uses the approved break after A and only reprints the two touched pages" do
      plan = planner.selected_plan

      plan.breaks.should == [1]
      plan.reprinted_pages.sort.should == [1, 2]
      plan.added_pages.should == []
    end

    it "freezes the preview so the selected reprint matches its first showing" do
      plan = planner.selected_plan
      plan.matches_preview?.should be true

      replayed = ReprintPlanner.new(updated,
        :endorsements => endorsements,
        :approved_breaks => [1, 2],
        :width_options => [{"parent" => 6, "code" => 4, "note" => 5}],
        :capacity => 2,
        :start_page_options => [
          {:start_page => 1, :initial_fill => 1},
          {:start_page => 2, :initial_fill => 0}
        ],
        :master_pages => {"P" => 2},
        :preexisting_renderings => {1 => true},
        :baseline_layout => baseline)

      same = replayed.plans.detect { |candidate| candidate.breaks == plan.breaks &&
                                                 candidate.page_option == plan.page_option }
      same.preview.should == plan.preview
    end

    it "rejects arrangements that overflow the room left on the first page" do
      overflowing = planner.plans.select do |plan|
        plan.page_option[:start_page] == 1 && plan.breaks == []
      end

      overflowing.length.should == 1
      overflowing.first.feasible?.should be false
      overflowing.first.overflow[:code].should == :segment_overflow
    end
  end

  describe "the multibyte shared-column width" do
    let(:width_four) { [{:name => "code", :fixed_width => 4}, {:name => "tail", :fixed_width => 4}] }

    let(:old_ledger) do
      Config.multibyte = true
      Ledger.from_descriptors([
        {:item_id => "R1", :cells => {"code" => "汉  ", "tail" => "X1"}},
        {:item_id => "R2", :cells => {"code" => "AB",   "tail" => "X2"}}
      ], width_four)
    end

    let(:old_layout) { old_ledger.paginate([], :capacity => 10) }

    let(:new_ledger) do
      Ledger.from_descriptors([
        {:item_id => "R1", :cells => {"code" => "AB", "tail" => "X1"}},
        {:item_id => "R2", :cells => {"code" => "AB", "tail" => "X2"}}
      ], width_four)
    end

    let(:planner) do
      ReprintPlanner.new(new_ledger,
        :endorsements => [
          Endorsement.byte_start("R1", "tail", old_layout.byte_start_of("R1", "tail")),
          Endorsement.byte_start("R2", "tail", old_layout.byte_start_of("R2", "tail"))
        ],
        :approved_breaks => [],
        :width_options => [
          {"code" => 4, "tail" => 4},
          {"code" => 5, "tail" => 4}
        ],
        :capacity => 10,
        :baseline_layout => old_layout)
    end

    after { Config.multibyte = false }

    it "records the original one-byte difference between the two byte starts" do
      old_layout.byte_start_of("R1", "tail").should == 9
      old_layout.byte_start_of("R2", "tail").should == 8
    end

    it "has no feasible width once both byte starts are locked" do
      planner.feasible?.should be false
      planner.selected_plan.should be_nil
    end

    it "reports the stuck lines, grid positions and byte starts for the desk" do
      blockers = planner.blockers

      r1 = blockers.detect { |b| b[:target_id] == "R1" }
      r2 = blockers.detect { |b| b[:target_id] == "R2" }

      r1[:original_line].should == 1
      r1[:page].should == 1
      r1[:line].should == 1
      r1[:expected_byte].should == 9
      r1[:actual_byte].should == 8
      r1[:column_widths].should == {"code" => 4, "tail" => 4}

      r2[:original_line].should == 2
      r2[:expected_byte].should == 8
      r2[:actual_byte].should == 9
      r2[:column_widths].should == {"code" => 5, "tail" => 4}
    end

    it "dedupes plans that render identical paper" do
      signatures = planner.feasible_plans
      signatures.should == []

      all_signatures = planner.plans.collect(&:signature)
      all_signatures.length.should == all_signatures.uniq.length
    end
  end

  describe "cost ordering" do
    it "prefers fewer reprinted pages and then fewer added pages" do
      columns = [{:name => "code", :fixed_width => 2}]
      baseline = Ledger.from_descriptors([
        {:item_id => "A", :cells => {"code" => "A"}},
        {:item_id => "B", :cells => {"code" => "B"}}
      ], columns).paginate([], :capacity => 2)

      updated = Ledger.from_descriptors([
        {:item_id => "A", :cells => {"code" => "A"}},
        {:item_id => "B", :cells => {"code" => "B"}}
      ], columns)

      planner = ReprintPlanner.new(updated,
        :width_options => [{"code" => 2}, {"code" => 3}],
        :approved_breaks => [1],
        :capacity => 2,
        :baseline_layout => baseline)

      plans = planner.feasible_plans
      (plans.first.cost <=> plans.last.cost).should <= 0
      plans.first.width_map.should == {"code" => 2}
    end
  end
end
