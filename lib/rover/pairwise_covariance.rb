module Rover
  # Mergeable sufficient statistics for a weighted pairwise sample covariance.
  #
  # A summary can be calculated at one location and merged with summaries from
  # other locations without access to the original rows.
  class PairwiseCovariance
    attr_reader :count, :weight, :sum_weight_sq, :co_moment, :m2_x, :m2_y

    def initialize(data = nil, x: nil, y: nil, weights: nil, **options)
      @count = 0
      @weight = 0.0
      @sum_weight_sq = 0.0
      @mean_dx = 0.0
      @mean_dy = 0.0
      @m2_x = 0.0
      @m2_y = 0.0
      @co_moment = 0.0
      @origin_x = nil
      @origin_y = nil

      if data.is_a?(Hash)
        merge!(self.class.from_h(data))
      elsif !data.nil?
        raise ArgumentError, "Cannot cast to pairwise covariance summary: #{data.class.name}"
      end

      unless x.nil? || y.nil?
        other = self.class.from_vectors(x, y, weights: weights, **options)
        merge!(other)
      end
    end

    def self.from_vectors(x, y, weights: nil, **options)
      x = x.to_a if !x.is_a?(Array) && x.respond_to?(:to_a)
      y = y.to_a if !y.is_a?(Array) && y.respond_to?(:to_a)
      weights = weights.to_a if !weights.nil? && !weights.is_a?(Array) && weights.respond_to?(:to_a)

      raise ArgumentError, "Different sizes: #{x.size} and #{y.size}" if x.size != y.size
      weights ||= Array.new(x.size, 1)

      if weights.size != x.size
        raise ArgumentError, "Different sizes: #{x.size} and #{weights.size}"
      end

      calibration = calibration_options(options)
      summary = new
      x.zip(y, weights) do |xv, yv, wv|
        next if missing?(xv) || missing?(yv) || wv.nil?
        next if wv.is_a?(Numeric) && wv.zero?

        summary.add(
          calibration[:x_scale] * xv + calibration[:x_offset],
          calibration[:y_scale] * yv + calibration[:y_offset],
          wv
        )
      end
      summary
    end

    def self.calibration_options(options)
      options = options.transform_keys(&:to_sym)

      if options.key?(:calibration) || options.key?(:calibrate)
        calibration = options.delete(:calibration) || options.delete(:calibrate)
        calibration = calibration.transform_keys(&:to_sym)
        options = calibration.merge(options)
      end

      known = [
        :x_scale, :x_offset, :y_scale, :y_offset,
        :scale_x, :offset_x, :scale_y, :offset_y,
        :x_factor, :y_factor, :x_shift, :y_shift,
        :scale, :offset
      ]
      unknown = options.keys - known
      raise ArgumentError, "unknown keywords: #{unknown.join(", ")}" if unknown.any?

      x_scale = options[:x_scale] || options[:scale_x] || options[:x_factor] || options[:scale] || 1
      x_offset = options[:x_offset] || options[:offset_x] || options[:x_shift] || options[:offset] || 0
      y_scale = options[:y_scale] || options[:scale_y] || options[:y_factor] || options[:scale] || 1
      y_offset = options[:y_offset] || options[:offset_y] || options[:y_shift] || options[:offset] || 0

      if x_scale.is_a?(Hash) || y_scale.is_a?(Hash)
        scale = x_scale.is_a?(Hash) ? x_scale : y_scale
        x_scale = scale[:x] || scale["x"] || scale[:scale_x] || scale["scale_x"] || 1
        y_scale = scale[:y] || scale["y"] || scale[:scale_y] || scale["scale_y"] || 1
      end

      if x_offset.is_a?(Hash) || y_offset.is_a?(Hash)
        offset = x_offset.is_a?(Hash) ? x_offset : y_offset
        x_offset = offset[:x] || offset["x"] || offset[:offset_x] || offset["offset_x"] || 0
        y_offset = offset[:y] || offset["y"] || offset[:offset_y] || offset["offset_y"] || 0
      end

      {
        x_scale: x_scale.to_f,
        x_offset: x_offset.to_f,
        y_scale: y_scale.to_f,
        y_offset: y_offset.to_f
      }
    end

    def self.from_h(hash)
      return new if hash.nil?
      return hash if hash.is_a?(PairwiseCovariance)

      hash = hash.transform_keys(&:to_s)
      summary = new

      weight = hash["weight"] || hash["total_weight"] || hash["sum_weight"] || hash["weight_sum"] || hash["sum_w"] || 0
      sum_weight_sq = hash["sum_weight_sq"] || hash["sum_weight_squared"] || hash["sum_squared_weights"] || hash["weight_sq_sum"] || hash["sum_w2"] || hash["sum_sq_weight"] || 0
      count = hash["count"] || hash["n"] || hash["pairs"] || hash["pair_count"] || hash["valid_count"]
      count ||= 1 if weight.to_f > 0

      return summary if count.to_i == 0 || weight.to_f == 0

      weight = weight.to_f
      sum_weight_sq = sum_weight_sq.to_f

      mean_x = hash["mean_x"] || hash["x_mean"] || hash["weighted_mean_x"]
      mean_y = hash["mean_y"] || hash["y_mean"] || hash["weighted_mean_y"]

      sum_wx = hash["sum_wx"] || hash["sum_weighted_x"]
      sum_wy = hash["sum_wy"] || hash["sum_weighted_y"]
      sum_wxy = hash["sum_wxy"] || hash["sum_weighted_xy"] || hash["sum_weighted_products"]
      sum_wxx = hash["sum_wxx"] || hash["sum_wx2"] || hash["sum_weighted_x2"]
      sum_wyy = hash["sum_wyy"] || hash["sum_wy2"] || hash["sum_weighted_y2"]

      mean_x ||= sum_wx.to_f / weight if sum_wx
      mean_y ||= sum_wy.to_f / weight if sum_wy

      co_moment = hash["co_moment"] || hash["comoment"] || hash["covariance_numerator"] || hash["c_xy"]
      co_moment = sum_wxy.to_f - sum_wx.to_f * sum_wy.to_f / weight if co_moment.nil? && sum_wxy && sum_wx && sum_wy
      if co_moment.nil? && hash["covariance"]
        denominator = weight - sum_weight_sq / weight
        co_moment = hash["covariance"].to_f * denominator
      end
      co_moment ||= 0

      m2_x = hash["m2_x"] || hash["c_xx"]
      m2_x = sum_wxx.to_f - sum_wx.to_f * sum_wx.to_f / weight if m2_x.nil? && sum_wxx && sum_wx
      m2_y = hash["m2_y"] || hash["c_yy"]
      m2_y = sum_wyy.to_f - sum_wy.to_f * sum_wy.to_f / weight if m2_y.nil? && sum_wyy && sum_wy

      summary.instance_variable_set(:@count, count.to_i)
      summary.instance_variable_set(:@weight, weight)
      summary.instance_variable_set(:@sum_weight_sq, sum_weight_sq)
      summary.instance_variable_set(:@m2_x, (m2_x || 0).to_f)
      summary.instance_variable_set(:@m2_y, (m2_y || 0).to_f)

      if mean_x && mean_y
        summary.instance_variable_set(:@origin_x, mean_x.to_f)
        summary.instance_variable_set(:@origin_y, mean_y.to_f)
      end

      summary.instance_variable_set(:@co_moment, co_moment.to_f)
      summary
    end

    # Combine summaries without modifying any of them.
    def self.combine(*summaries)
      summaries = unpack_summaries(summaries)
      summaries = summaries.flatten

      summaries.reduce(new) do |result, summary|
        result.merge(summary.is_a?(PairwiseCovariance) ? summary : from_h(summary))
      end
    end
    class << self
      alias_method :merge_all, :combine
      alias_method :merge, :combine
      alias_method :summarize, :combine
    end

    def self.unpack_summaries(summaries)
      if summaries.size == 1
        value = summaries.first
        if !value.is_a?(PairwiseCovariance) && !value.is_a?(Hash) && value.respond_to?(:to_a)
          return value.to_a
        end
      end
      summaries
    end

    def self.from_rows(rows)
      combine(rows.to_a)
    end

    def self.from_data_frame(df, x, y, weights = nil, **options)
      df.cov_summary(x, y, weights, **options)
    end
    class << self
      alias_method :from_table, :from_rows
    end

    def self.from_hash(hash)
      from_h(hash)
    end

    def add(x, y, weight = 1)
      weight = weight.to_f
      unless weight.finite? && weight > 0
        raise ArgumentError, "Weights must be positive"
      end
      x = x.to_f
      y = y.to_f

      if @count == 0
        @origin_x = x
        @origin_y = y
        @mean_dx = 0.0
        @mean_dy = 0.0
        @m2_x = 0.0
        @m2_y = 0.0
      else
        if @origin_x.nil? || @origin_y.nil?
          @origin_x = x - @mean_dx
          @origin_y = y - @mean_dy
        end

        dx = x - @origin_x
        dy = y - @origin_y
        new_weight = @weight + weight
        delta_x = dx - @mean_dx
        delta_y = dy - @mean_dy

        @mean_dx += (weight / new_weight) * delta_x
        @mean_dy += (weight / new_weight) * delta_y
        @m2_x += weight * delta_x * (dx - @mean_dx)
        @m2_y += weight * delta_y * (dy - @mean_dy)
        @co_moment += weight * delta_x * (dy - @mean_dy)
        @weight = new_weight
      end

      @weight = weight if @count == 0
      @sum_weight_sq += weight * weight
      @count += 1
      self
    end

    def merge(other)
      unless other.is_a?(PairwiseCovariance)
        raise ArgumentError, "Must be a pairwise covariance summary"
      end

      return dup if other.count == 0
      return other.dup if count == 0

      result = dup
      total_weight = @weight + other.weight
      weight_b = other.weight

      other_dx = other.mean_dx_from(@origin_x)
      other_dy = other.mean_dy_from(@origin_y)
      delta_x = other_dx - @mean_dx
      delta_y = other_dy - @mean_dy
      correction = @weight * weight_b / total_weight

      result.instance_variable_set(:@mean_dx, @mean_dx + (weight_b / total_weight) * delta_x)
      result.instance_variable_set(:@mean_dy, @mean_dy + (weight_b / total_weight) * delta_y)
      result.instance_variable_set(:@m2_x, @m2_x + other.m2_x + delta_x * delta_x * correction)
      result.instance_variable_set(:@m2_y, @m2_y + other.m2_y + delta_y * delta_y * correction)
      result.instance_variable_set(:@co_moment, @co_moment + other.co_moment + delta_x * delta_y * correction)
      result.instance_variable_set(:@weight, total_weight)
      result.instance_variable_set(:@sum_weight_sq, @sum_weight_sq + other.sum_weight_sq)
      result.instance_variable_set(:@count, @count + other.count)
      result
    end
    alias_method :+, :merge
    alias_method :combine, :merge

    def merge!(other)
      replacement = merge(other)
      @count = replacement.count
      @weight = replacement.weight
      @sum_weight_sq = replacement.sum_weight_sq
      @mean_dx = replacement.instance_variable_get(:@mean_dx)
      @mean_dy = replacement.instance_variable_get(:@mean_dy)
      @m2_x = replacement.m2_x
      @m2_y = replacement.m2_y
      @co_moment = replacement.co_moment
      @origin_x = replacement.instance_variable_get(:@origin_x)
      @origin_y = replacement.instance_variable_get(:@origin_y)
      self
    end

    def mean_x
      return nil if @count == 0
      @origin_x + @mean_dx
    end
    alias_method :x_mean, :mean_x

    def mean_y
      return nil if @count == 0
      @origin_y + @mean_dy
    end
    alias_method :y_mean, :mean_y

    def total_weight
      @weight
    end
    alias_method :weight_sum, :total_weight
    alias_method :sum_weight, :total_weight

    def n
      @count
    end
    alias_method :pair_count, :n
    alias_method :valid_count, :n

    def weight_sq_sum
      @sum_weight_sq
    end
    alias_method :sum_squared_weights, :weight_sq_sum

    # The denominator of the weighted sample covariance:
    #
    #   sum(weights) - sum(weights ** 2) / sum(weights)
    #
    # This is zero when there are fewer than two distinct weighted
    # observations, so no sample covariance can be estimated.
    def denominator
      return 0.0 if @weight == 0
      @weight - @sum_weight_sq / @weight
    end

    def sufficient?
      @count >= 2 && denominator > 0
    end
    alias_method :enough?, :sufficient?
    alias_method :estimable?, :sufficient?

    def insufficient?
      !sufficient?
    end

    def covariance
      return nil unless sufficient?
      @co_moment / denominator
    end
    alias_method :cov, :covariance
    alias_method :sample_covariance, :covariance
    alias_method :value, :covariance

    def var_x
      return nil unless sufficient?
      @m2_x / denominator
    end

    def var_y
      return nil unless sufficient?
      @m2_y / denominator
    end

    def correlation
      return nil unless sufficient?
      denominator = self.denominator
      return nil if denominator <= 0
      x_var = @m2_x / denominator
      y_var = @m2_y / denominator
      return nil if x_var <= 0 || y_var <= 0
      @co_moment / Math.sqrt(@m2_x * @m2_y)
    end
    alias_method :corr, :correlation

    def covariance_or_nan
      covariance || Float::NAN
    end

    def status
      sufficient? ? :ok : :insufficient
    end

    def insufficient_reason
      return nil if sufficient?

      if @count == 0
        "no paired observations"
      elsif @count < 2
        "fewer than two paired observations"
      else
        "sample covariance denominator is zero"
      end
    end

    def to_h
      {
        "count" => @count,
        "weight" => @weight,
        "sum_weight_sq" => @sum_weight_sq,
        "mean_x" => mean_x,
        "mean_y" => mean_y,
        "m2_x" => @m2_x,
        "m2_y" => @m2_y,
        "co_moment" => @co_moment,
        "covariance" => covariance,
        "sufficient" => sufficient?
      }
    end

    def inspect
      "#<Rover::PairwiseCovariance count=#{@count} weight=#{@weight} covariance=#{covariance.inspect}>"
    end
    alias_method :to_s, :inspect

    def dup
      copy = self.class.new
      copy.instance_variable_set(:@count, @count)
      copy.instance_variable_set(:@weight, @weight)
      copy.instance_variable_set(:@sum_weight_sq, @sum_weight_sq)
      copy.instance_variable_set(:@mean_dx, @mean_dx)
      copy.instance_variable_set(:@mean_dy, @mean_dy)
      copy.instance_variable_set(:@m2_x, @m2_x)
      copy.instance_variable_set(:@m2_y, @m2_y)
      copy.instance_variable_set(:@co_moment, @co_moment)
      copy.instance_variable_set(:@origin_x, @origin_x)
      copy.instance_variable_set(:@origin_y, @origin_y)
      copy
    end

    protected

    def mean_dx_from(origin_x)
      return mean_x - origin_x unless @origin_x
      (@origin_x - origin_x) + @mean_dx
    end

    def mean_dy_from(origin_y)
      return mean_y - origin_y unless @origin_y
      (@origin_y - origin_y) + @mean_dy
    end

    def self.missing?(value)
      value.nil? || (value.is_a?(Float) && value.nan?)
    end

    def missing?(value)
      self.class.missing?(value)
    end
  end
end

