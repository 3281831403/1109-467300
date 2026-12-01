module MARC
  module YearCheck
    # Command line entry point for the offline year check.
    #
    #   bin/yearcheck check [--dir PACKAGE] [--version V | --all]
    #                      [--out DIR] [--apply] [--strict]
    #   bin/yearcheck dc [--marc records.mrc] [--out dublin-core.json]
    class CLI
      DEFAULT_PACKAGE = File.expand_path("../../../examples/yearcheck", __dir__)

      def self.run(argv)
        new.run(argv)
      end

      def run(argv)
        args = argv.dup
        command = if args.first && !args.first.start_with?("-")
                    args.shift
                  else
                    "check"
                  end

        case command
        when "check" then run_check(args)
        when "dc", "dublin-core" then run_dc(args)
        when "help", "-h", "--help" then puts help; 0
        else
          warn "未知命令：#{command}"
          warn help
          2
        end
      rescue YearCheck::Error => error
        warn "核年失败：#{error.message}"
        2
      rescue StandardError => error
        warn "运行错误：#{error.class}: #{error.message}"
        warn error.backtrace.first(12).join("\n") if ENV["YEARCHECK_DEBUG"]
        2
      end

      private

      def run_check(args)
        options = { dir: DEFAULT_PACKAGE, version: nil, all: false, out: nil,
                    apply: false, strict: false }
        parser = OptionParser.new do |opts|
          opts.banner = "用法：yearcheck check [选项]"
          opts.on("--dir DIR", "核查包目录（含 alignment.json 与 errata/）") do |value|
            options[:dir] = value
          end
          opts.on("--version V", "按收到的勘误版本核年（如 1、2）") do |value|
            options[:version] = value
          end
          opts.on("--all", "对勘误包内全部版本各出一份报告") { options[:all] = true }
          opts.on("--out DIR", "报告输出目录（默认 <包>/reports）") { |value| options[:out] = value }
          opts.on("--apply", "可盖章时另写解析后日期的 MARC 副本 records.stamped-vN.mrc") do
            options[:apply] = true
          end
          opts.on("--strict", "存在不能同时盖章的版本时以退出码 1 结束") { options[:strict] = true }
          opts.on("-h", "--help", "显示帮助") { puts opts; exit 0 }
        end
        parser.parse!(args)

        package = Package.from_directory(options[:dir])
        out_dir = options[:out] || File.join(package.dir, "reports")
        FileUtils.mkdir_p(out_dir)
        DublinCoreTable.write_json(package, File.join(out_dir, "dublin-core.json"))

        versions = if options[:all]
                     package.version_names
                   elsif options[:version]
                     [options[:version].to_s]
                   else
                     [package.latest_version]
                   end

        worst_verdict = "can_stamp_all"
        versions.each do |version|
          report = Checker.new(package).run(version)
          paths = report.write(out_dir, apply: options[:apply], package: package)
          worst_verdict = report.verdict if report.verdict != "can_stamp_all"

          puts "== 离线核年 · 勘误版本 v#{version} =="
          puts "结论：#{report.stampable_all? ? "可给所有相关组同时签发行年" : "不能给两组同时盖章（冲突见报告第七节）"}"
          report.stamps.each do |stamp|
            puts "  盖章 #{stamp["batch"]} / #{stamp["original_ticket"]} -> #{stamp["year"]}（#{stamp["resolved_date"]}）"
          end
          report.data["errata"].each do |erratum|
            used = report.data["assignments"].find do |assignment|
              assignment.dig("erratum", "uid") == erratum["uid"]
            end
            if used
              puts "  勘误 #{erratum["sheet_id"]}（#{erratum["mask"]}）实际用于 #{used["target_label"]}"
            else
              puts "  勘误 #{erratum["sheet_id"]}（#{erratum["mask"]}）本版未分配到原字段"
            end
          end
          puts "报告：#{paths[:markdown]}"
          puts "数据：#{paths[:json]}"
          puts "盖章表：#{paths[:stamps_markdown]}"
          puts "盖章 MARC：#{paths[:stamped_marc]}" if paths[:stamped_marc]
          puts
        end
        puts "例行 Dublin Core 表：#{File.join(out_dir, "dublin-core.json")}"

        options[:strict] && worst_verdict != "can_stamp_all" ? 1 : 0
      end

      def run_dc(args)
        options = { marc: File.join(DEFAULT_PACKAGE, "data", "records.mrc"), out: nil }
        parser = OptionParser.new do |opts|
          opts.banner = "用法：yearcheck dc [--marc records.mrc] [--out dublin-core.json]"
          opts.on("--marc FILE", "MARC21 记录文件") { |value| options[:marc] = value }
          opts.on("--out FILE", "把 JSON 表写入文件而不是标准输出") { |value| options[:out] = value }
          opts.on("-h", "--help", "显示帮助") { puts opts; exit 0 }
        end
        parser.parse!(args)

        rows = []
        MARC::Reader.new(options[:marc]).each do |record|
          rows << { "001" => record["001"]&.value }.merge(record.to_dublin_core)
        end
        json = JSON.pretty_generate(rows)
        if options[:out]
          File.write(options[:out], json)
          puts "Dublin Core 表已写出：#{options[:out]}（#{rows.size} 条）"
        else
          puts json
        end
        0
      end

      def help
        <<~HELP
          MARC::YearCheck #{VERSION} — 离线核年入口

          用法：
            bin/yearcheck check [--dir 核查包] [--version 版本 | --all]
                               [--out 输出目录] [--apply] [--strict]
            bin/yearcheck dc [--marc records.mrc] [--out dublin-core.json]

          核查包目录约定：
            alignment.json        组/关系/已证范围/独立卷/勘误版本清单
            data/records.mrc      Ruby MARC 读取的原编目票（001 为馆号）
            errata/v1.json ...   按收到版本排列的勘误（原票号、掩码、允许原字段）

          示例：
            bin/yearcheck check --version 1
            bin/yearcheck check --all --apply
        HELP
      end
    end
  end
end
