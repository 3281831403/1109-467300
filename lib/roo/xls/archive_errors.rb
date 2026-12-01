module Roo
  module Xls
    # Base class for all archive-intake errors.
    class ArchiveError < StandardError; end

    # Raised when a char-table version is requested that has not been registered.
    class UnknownCharTable < ArchiveError
      def initialize(version, available_versions)
        super(
          "未知字表版本 #{version.inspect}；已登记版本：" \
          "#{available_versions.map(&:inspect).join(', ')}"
        )
      end
    end

    # Char-table versions are immutable: a version id can only be registered once.
    class DuplicateCharTable < ArchiveError
      def initialize(version)
        super("字表版本 #{version.inspect} 已登记，字表换版请使用新的版本号")
      end
    end

    # Raised when a source original number is not registered at the intake.
    class SourceNotFound < ArchiveError
      def initialize(source_id)
        super("源原件号 #{source_id.inspect} 尚未在入仓口登记")
      end
    end

    # Raised when no registered page displays the requested name under the current table.
    class PageNotFound < ArchiveError
      attr_reader :display_name, :table_version

      def initialize(display_name, table_version)
        @display_name = display_name
        @table_version = table_version
        super(
          "字表 #{table_version.inspect} 下没有显示名为 " \
          "#{display_name.inspect} 的页"
        )
      end
    end

    # Raised when a display-name request matches several physical pages.
    # The candidates carry each page's real physical sequence number so the
    # archivist can choose a page and claim it by physical number.
    class AmbiguousPageName < ArchiveError
      attr_reader :query, :table_version, :candidates

      def initialize(query, table_version, candidates)
        @query = query
        @table_version = table_version
        @candidates = candidates
        choices = candidates.map do |candidate|
          "源原件 #{candidate.source_id} 的物理第 #{candidate.page_no} 页" \
          "（原工作表名 #{candidate.raw_name.inspect}，当前显示名 " \
          "#{candidate.display_name.inspect}）"
        end
        super(
          "显示名 #{query.inspect} 在字表 #{table_version.inspect} 下有 " \
          "#{candidates.size} 个候选：#{choices.join('；')}。" \
          '请按各自的实际页号选择，并用物理页号领取。'
        )
      end
    end
  end
end
