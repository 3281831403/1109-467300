# frozen_string_literal: true

require 'optparse'
require_relative '../../creek'

module Creek
  module MoveTable
    class CLI
      def self.run(argv)
        new.run(argv)
      end

      def run(argv)
        options = { strict: false }
        parser = OptionParser.new do |opts|
          opts.banner = '用法: move_table_review --xlsx 原表.xlsx --draft 拟稿.json [--json 更正单.json] [--markdown 更正单.md] [--strict]'
          opts.on('--xlsx PATH', '原始移库表 XLSX（只读，不会修改）') { |path| options[:xlsx] = path }
          opts.on('--draft PATH', '拟签批次 JSON（候选、成本、强制变更）') { |path| options[:draft] = path }
          opts.on('--json PATH', '写出 JSON 更正单') { |path| options[:json] = path }
          opts.on('--markdown PATH', '写出 Markdown 更正单') { |path| options[:markdown] = path }
          opts.on('--strict', '找不到合法组合时以退出码 2 结束') { options[:strict] = true }
          opts.on('-h', '--help', '显示帮助') { puts opts; return 0 }
        end
        parser.parse!(argv)

        if options[:draft].nil?
          warn parser.banner
          return 1
        end

        order = Creek::MoveTable.review(xlsx_path: options[:xlsx], draft_path: options[:draft])
        report = order.to_h

        if options[:json]
          File.write(options[:json], order.to_json)
          puts "JSON 更正单已写出: #{options[:json]}"
        end
        if options[:markdown]
          markdown = Creek::MoveTable.render_markdown(order)
          File.write(options[:markdown], markdown)
          puts "Markdown 更正单已写出: #{options[:markdown]}"
        end

        chosen = report['chosen']
        if report['status'] == 'accepted'
          puts "结论: 存在同批可收更正，最低总成本 #{report['summary']['total_cost']}"
          chosen.each do |choice|
            puts "  #{choice['cell']}: #{choice['original']} -> #{choice['proposed']} (成本 #{choice['candidate_cost']})"
          end
          0
        else
          stuck = report.dig('blocked', 'stuck_cells') || []
          warn "结论: 找不到合法组合；卡住的格: #{stuck.join(', ')}"
          if options[:strict]
            2
          else
            0
          end
        end
      rescue StandardError => e
        warn "核稿失败: #{e.class}: #{e.message}"
        warn e.backtrace.first(8).join("\n") if ENV['MOVE_TABLE_DEBUG']
        1
      end
    end
  end
end
