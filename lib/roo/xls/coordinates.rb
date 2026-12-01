module Roo
  module Xls
    # Parses and normalizes original logical cell coordinates such as "B2".
    # Coordinates are never rewritten by character-table reinterpretation.
    module Coordinates
      module_function

      COORDINATE_PATTERN = /\A([A-Z]+)([1-9]\d*)\z/

      def parse(coordinate)
        text = coordinate.to_s.strip.upcase.delete('$')
        match = COORDINATE_PATTERN.match(text)
        unless match
          raise ArgumentError,
                "无法解析逻辑坐标 #{coordinate.inspect}（应为如 \"B2\" 的坐标）"
        end

        [match[2].to_i, column_to_number(match[1])]
      end

      def column_to_number(letters)
        result = 0
        letters.to_s.upcase.each_char do |char|
          result = result * 26 + (char.ord - 64)
        end
        result
      end

      # Accepts the same calling styles as Roo's cell access:
      #   cell("B2") / cell("B", 2) / cell(2, "B") / cell(2, 2)
      def normalize_arguments(arguments)
        case arguments.length
        when 1
          only = arguments.first
          return parse(only) if only.is_a?(String)

          raise ArgumentError,
                "单参数读取需要坐标字符串，如 cell(\"B2\")，收到 #{only.inspect}"
        when 2
          first, second = arguments
          if first.is_a?(String) && second.is_a?(Integer)
            [second, column_to_number(first)]
          elsif first.is_a?(Integer) && second.is_a?(String)
            [first, column_to_number(second)]
          elsif first.is_a?(Integer) && second.is_a?(Integer)
            [first, second]
          else
            raise ArgumentError, "不支持的单元格参数：#{arguments.inspect}"
          end
        else
          raise ArgumentError, "cell 接受 1 或 2 个参数，收到 #{arguments.length} 个"
        end
      end
    end
  end
end
