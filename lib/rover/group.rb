module Rover
  class Group
    def initialize(df, columns)
      @df = df
      @columns = columns
      check_columns
    end

    def group(*columns)
      Group.new(@df, @columns + columns.flatten)
    end

    [:count, :max, :min, :mean, :median, :percentile, :sum, :std, :var].each do |name|
      define_method(name) do |*args|
        n = [name, args.first].compact.join("_")

        rows = []
        grouped_dfs.each do |k, df|
          rows << k.merge(n => df.send(name, *args))
        end

        DataFrame.new(rows)
      end
    end

    # Per-group weighted pairwise covariance summaries.
    def cov_summary(x = nil, y = nil, weights = nil, **options)
      x, y, weights, options = cov_args(x, y, weights, options)
      return DataFrame.new if x.nil? || y.nil?

      rows = []
      grouped_dfs.each do |k, df|
        summary = df.cov_summary(x, y, weights, **options)
        rows << k.merge(format_cov_summary(summary, x, y))
      end

      DataFrame.new(rows)
    end
    alias_method :covariance_summary, :cov_summary
    alias_method :pairwise_covariance, :cov_summary
    alias_method :weighted_cov_summary, :cov_summary

    # Per-group weighted pairwise covariance values.
    def cov(x, y, weights = nil, **options)
      x, y, weights, options = cov_args(x, y, weights, options)

      n = ["cov", x, y].join("_")
      rows = []
      grouped_dfs.each do |k, df|
        rows << k.merge(n => df.cov(x, y, weights, **options))
      end

      DataFrame.new(rows)
    end
    alias_method :covariance, :cov
    alias_method :weighted_covariance, :cov

    # Merge all per-group summaries into a single within-store summary.
    def merged_cov_summary(x = nil, y = nil, weights = nil, **options)
      summary = cov_summary(x, y, weights, **options)
      PairwiseCovariance.combine(summary.to_a)
    end
    alias_method :combined_cov_summary, :merged_cov_summary
    alias_method :cov_total, :merged_cov_summary

    # Pairwise summaries for every pair of columns.
    #
    # Missing values are dropped independently for each pair, so a missing
    # reading only removes the row from pairs that involve that column.
    def cov_matrix(weights = nil, columns: nil, **options)
      columns ||= [@df.keys, @columns].flatten.uniq.select { |k| @df[k].numeric? }
      columns = columns.map(&:to_s)
      columns -= [weights.to_s] if weights.is_a?(String) || weights.is_a?(Symbol)

      columns.each do |c|
        raise KeyError.new("Missing column: #{c}", receiver: @df, key: c) unless @df.include?(c)
        raise ArgumentError, "Column must be numeric: #{c}" unless @df[c].numeric?
      end

      rows = {}
      columns.each do |x|
        rows[x] = {}
        columns.each do |y|
          rows[x][y] = cov_summary(x, y, weights, **options)
        end
      end
      rows
    end
    alias_method :covariance_matrix, :cov_matrix
    alias_method :covariance_summaries, :cov_matrix

    # Merge each column-pair's per-group summaries into within-store totals.
    def merged_cov_matrix(weights = nil, columns: nil, **options)
      cov_matrix(weights, columns: columns, **options).transform_values do |row|
        row.transform_values { |summaries| PairwiseCovariance.combine(summaries.to_a) }
      end
    end
    alias_method :combined_cov_matrix, :merged_cov_matrix

    def plot(*args, **options)
      raise ArgumentError, "Multiple groups not supported" if @columns.size > 1
      # same message as Ruby
      raise ArgumentError, "unknown keyword: :group" if options.key?(:group)

      @df.plot(*args, **options, group: @columns.first)
    end

    private

    def cov_args(x, y, weights, options)
      x = x&.to_s
      y = y&.to_s
      weights = weights.to_s if weights.is_a?(Symbol)
      [x, y, weights, options]
    end

    def format_cov_summary(summary, x, y)
      summary.to_h
    end

    # TODO make more efficient
    def grouped_dfs
      # cache here so we can reuse for multiple calculations if needed
      @grouped_dfs ||= begin
        groups = Hash.new { |hash, key| hash[key] = [] }
        i = 0
        @df.each_row do |row|
          groups[row.slice(*@columns)] << i
          i += 1
        end

        result = {}
        groups.keys.each do |k|
          result[k] = @df[groups[k]]
        end
        result
      end
    end

    def check_columns
      raise ArgumentError, "No columns given" if @columns.empty?

      missing_keys = @columns - @df.keys
      raise ArgumentError, "Missing keys: #{missing_keys.join(", ")}" if missing_keys.any?
    end
  end
end
