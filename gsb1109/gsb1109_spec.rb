# frozen_string_literal: true

require_relative "bit_layout"

# GSB1109-PERSONAL-41881 场景登记事实（由题面形式化）。
# 所有判定只依赖这里的原列身份、批准组合、模型登记范围与许可位置；
# 更换登记台账时求解器与核验流程可原样复用。
module Gsb1109Spec
  TASK_ID = "GSB1109-PERSONAL-41881"
  ARTIFACT_DIR = File.expand_path("artifacts", __dir__)

  FIELD_JIA = "sig_jia" # 信号甲（原栏）
  FIELD_YI = "sig_yi"   # 信号乙
  FIELD_BING = "sig_bing" # 信号丙

  FIELD_ORDER = [FIELD_JIA, FIELD_YI, FIELD_BING].freeze
  FIELD_LABELS = {
    FIELD_JIA => "信号甲",
    FIELD_YI => "信号乙",
    FIELD_BING => "信号丙"
  }.freeze

  BASELINE = "0" # 两版模型 Rover one_hot(drop: true) 照旧省掉的基准类

  JIA = BitLayout::ColumnId.new(FIELD_JIA, "1").freeze  # 甲的已登记保留独热列 sig_jia_1
  YI = BitLayout::ColumnId.new(FIELD_YI, "1").freeze     # 乙 sig_yi_1
  BING = BitLayout::ColumnId.new(FIELD_BING, "1").freeze # 丙 sig_bing_1

  COLUMNS = [JIA, YI, BING].freeze

  # 给新位列表的许可位置（1 基槽号）：甲只准第一槽，丙只准第二槽，乙任一槽
  PERMISSIONS = {
    JIA => [1],
    BING => [2],
    YI => [1, 2]
  }.freeze

  MODELS = [
    { id: "quality-model-v1", label: "旧质量模型 M1（声明业务行范围：北区+西区）", range: %w[北 西] },
    { id: "quality-model-v2", label: "旧质量模型 M2（声明业务行范围：东区+西区）", range: %w[东 西] }
  ].freeze

  # 各模型已用的原 Rover 独热列，按模型原始特征向量位置登记；
  # scope_regions = 该登记在模型声明范围内、且该信号实际使用的区段（真正读到的合法行）。
  REGISTRATIONS = [
    # M1 原始列序：甲位(pos1)、丙位(pos2)、乙位(pos3)
    BitLayout::Registration.new(
      model_id: "quality-model-v1", model_label: MODELS[0][:label], position: 1,
      column: JIA, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[北]
    ),
    BitLayout::Registration.new(
      model_id: "quality-model-v1", model_label: MODELS[0][:label], position: 2,
      column: BING, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[北 西]
    ),
    BitLayout::Registration.new(
      model_id: "quality-model-v1", model_label: MODELS[0][:label], position: 3,
      column: YI, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[西]
    ),
    # M2 原始列序：乙位(pos1)、甲位(pos2)、丙位(pos3)
    BitLayout::Registration.new(
      model_id: "quality-model-v2", model_label: MODELS[1][:label], position: 1,
      column: YI, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[东 西]
    ),
    BitLayout::Registration.new(
      model_id: "quality-model-v2", model_label: MODELS[1][:label], position: 2,
      column: JIA, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[东]
    ),
    BitLayout::Registration.new(
      model_id: "quality-model-v2", model_label: MODELS[1][:label], position: 3,
      column: BING, baseline: BASELINE, trained_categories: %w[0 1], scope_regions: %w[西]
    )
  ].freeze

  # 批准的类别组合（合法输入全集）。
  # 历史实测样本与题面追加的“尚无实测但合法”的东区冲突组合同属交付依据；
  # 顺序按区段分组、每组首行为基准行，保证 Rover drop 首现类恰为登记基准 "0"。
  def self.approved_rows
    [
      BitLayout::LegalRow.new(id: "N-BASE", region: "北",
                              values: { FIELD_JIA => "0", FIELD_YI => nil, FIELD_BING => "0" },
                              tags: ["baseline_anchor", "approved_combination"]),
      BitLayout::LegalRow.new(id: "N-WITNESS-J1-B0", region: "北",
                              values: { FIELD_JIA => "1", FIELD_YI => nil, FIELD_BING => "0" },
                              tags: ["historical_sample", "north_jia1_bing0_witness"]),
      BitLayout::LegalRow.new(id: "N-J1-B1", region: "北",
                              values: { FIELD_JIA => "1", FIELD_YI => nil, FIELD_BING => "1" },
                              tags: ["approved_combination"]),
      BitLayout::LegalRow.new(id: "N-J0-B1", region: "北",
                              values: { FIELD_JIA => "0", FIELD_YI => nil, FIELD_BING => "1" },
                              tags: ["approved_combination"]),

      BitLayout::LegalRow.new(id: "E-BASE", region: "东",
                              values: { FIELD_JIA => "0", FIELD_YI => "0", FIELD_BING => nil },
                              tags: ["baseline_anchor", "approved_combination"]),
      BitLayout::LegalRow.new(id: "E-SAME-J1-Y1", region: "东",
                              values: { FIELD_JIA => "1", FIELD_YI => "1", FIELD_BING => nil },
                              tags: ["historical_sample", "east_jy_same"]),
      BitLayout::LegalRow.new(id: "E-SAME-J0-Y0", region: "东",
                              values: { FIELD_JIA => "0", FIELD_YI => "0", FIELD_BING => nil },
                              tags: ["historical_sample", "east_jy_same"]),
      # 题面要求补入的、尚无实测的合法组合：东区乙与甲不同（甲1乙0）
      BitLayout::LegalRow.new(id: "E-NEW-J1-Y0", region: "东",
                              values: { FIELD_JIA => "1", FIELD_YI => "0", FIELD_BING => nil },
                              tags: ["approved_added_unmeasured", "added_unmeasured", "east_jy_conflict"]),

      BitLayout::LegalRow.new(id: "W-BASE", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "0", FIELD_BING => "0" },
                              tags: ["baseline_anchor", "approved_combination"]),
      BitLayout::LegalRow.new(id: "W-SAME-Y1-B1", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "1", FIELD_BING => "1" },
                              tags: ["historical_sample", "west_yb_same"]),
      BitLayout::LegalRow.new(id: "W-SAME-Y0-B0", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "0", FIELD_BING => "0" },
                              tags: ["historical_sample", "west_yb_same"])
    ]
  end

  # 审查口全零歧义用例：基准类 / 缺报 / 训练未见新类 / 正常命中
  def self.review_rows
    [
      BitLayout::LegalRow.new(id: "RV-BASELINE-J", region: "北",
                              values: { FIELD_JIA => "0", FIELD_YI => "0", FIELD_BING => "0" },
                              tags: ["review_case", "zero_baseline"]),
      BitLayout::LegalRow.new(id: "RV-MISSING-B", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "1", FIELD_BING => "" },
                              tags: ["review_case", "zero_missing"]),
      BitLayout::LegalRow.new(id: "RV-UNSEEN-Y", region: "东",
                              values: { FIELD_JIA => "1", FIELD_YI => "9", FIELD_BING => nil },
                              tags: ["review_case", "zero_unseen"]),
      BitLayout::LegalRow.new(id: "RV-HIT-Y-B", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "1", FIELD_BING => "1" },
                              tags: ["review_case", "encoded_hit"])
    ]
  end

  # 供签封布局回放的另一批日常明细（组合取自批准空间，行序/编号不同）
  def self.daily_batch_rows
    [
      BitLayout::LegalRow.new(id: "D-0001", region: "北",
                              values: { FIELD_JIA => "1", FIELD_YI => nil, FIELD_BING => "0" },
                              tags: ["daily"]),
      BitLayout::LegalRow.new(id: "D-0002", region: "东",
                              values: { FIELD_JIA => "1", FIELD_YI => "0", FIELD_BING => nil },
                              tags: ["daily"]),
      BitLayout::LegalRow.new(id: "D-0003", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "1", FIELD_BING => "1" },
                              tags: ["daily"]),
      BitLayout::LegalRow.new(id: "D-0004", region: "北",
                              values: { FIELD_JIA => "0", FIELD_YI => nil, FIELD_BING => "0" },
                              tags: ["daily"]),
      BitLayout::LegalRow.new(id: "D-0005", region: "东",
                              values: { FIELD_JIA => "0", FIELD_YI => "0", FIELD_BING => nil },
                              tags: ["daily"]),
      BitLayout::LegalRow.new(id: "D-0006", region: "西",
                              values: { FIELD_JIA => nil, FIELD_YI => "0", FIELD_BING => "0" },
                              tags: ["daily"])
    ]
  end

  def self.build_spec(rows: approved_rows)
    BitLayout::Spec.new(
      task_id: TASK_ID,
      title: "分拣线两版旧质量模型共用 Rover 独热位列表布局",
      max_slots: 2,
      field_order: FIELD_ORDER,
      field_labels: FIELD_LABELS,
      columns: COLUMNS,
      registrations: REGISTRATIONS,
      rows: rows,
      permissions: PERMISSIONS,
      models: MODELS
    )
  end
end
