# frozen_string_literal: true

require_relative 'move_table/cell_ref'
require_relative 'move_table/validation_rule'
require_relative 'move_table/workbook_model'
require_relative 'move_table/list_resolver'
require_relative 'move_table/review'
require_relative 'move_table/report'

module Creek
  # Dependent dropdown review for transfer (移库) workbooks.
  #
  #   order = Creek::MoveTable.review(xlsx_path: 'table.xlsx', draft_path: 'draft.json')
  #   puts Creek::MoveTable::Report.render_markdown(order)
  module MoveTable
    module_function

    def review(xlsx_path:, draft_path:)
      spec = BatchSpec.load(draft_path)
      workbook_path = xlsx_path || spec.xlsx_path
      raise ArgumentError, '缺少原 XLSX 路径：请用 --xlsx 指定或在拟稿 JSON 中给出 xlsx' if workbook_path.nil?

      model = WorkbookModel.open(workbook_path)
      Review.new(model, spec).solve
    ensure
      model&.close
    end

    def render_markdown(order)
      Report.render_markdown(order)
    end
  end
end
