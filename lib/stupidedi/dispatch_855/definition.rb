# frozen_string_literal: true

require "stupidedi"
require "stupidedi/transaction_sets"

module Stupidedi
  module Dispatch855
    module Definition
      BuilderDsl = Stupidedi::TransactionSets::Builder
      Schema = Stupidedi::Schema
      SegmentRequirements = Stupidedi::Versions::FortyTen::SegmentReqs
      SegmentDefinitions = Stupidedi::Versions::FortyTen::SegmentDefs

      TRANSACTION_SET = BuilderDsl.build(
        "PR",
        "855",
        "Dispatch Allocation Purchase Order Acknowledgment",
        Schema::TableDef.header("1 - Header",
          SegmentDefinitions::ST.use(10, SegmentRequirements::Mandatory, Schema::RepeatCount.bounded(1)),
          SegmentDefinitions::BAK.use(20, SegmentRequirements::Mandatory, Schema::RepeatCount.bounded(1)),
          SegmentDefinitions::REF.use(30, SegmentRequirements::Optional, Schema::RepeatCount.unbounded)),
        Schema::TableDef.detail("2 - Detail",
          Schema::LoopDef.build("PO1", Schema::RepeatCount.bounded(10_000),
            SegmentDefinitions::PO1.use(10, SegmentRequirements::Mandatory, Schema::RepeatCount.bounded(1)),
            SegmentDefinitions::PO4.use(20, SegmentRequirements::Optional, Schema::RepeatCount.unbounded),
            SegmentDefinitions::ACK.use(30, SegmentRequirements::Optional, Schema::RepeatCount.unbounded),
            SegmentDefinitions::REF.use(40, SegmentRequirements::Optional, Schema::RepeatCount.unbounded))),
        Schema::TableDef.summary("3 - Summary",
          Schema::LoopDef.build("CTT", Schema::RepeatCount.bounded(1),
            SegmentDefinitions::CTT.use(10, SegmentRequirements::Optional, Schema::RepeatCount.bounded(1))),
          SegmentDefinitions::SE.use(30, SegmentRequirements::Optional, Schema::RepeatCount.bounded(1))))
    end
  end
end
