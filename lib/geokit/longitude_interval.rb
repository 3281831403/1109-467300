module Geokit
  # A closed interval of longitudes that is walked from west to east.
  #
  # A normal arc has a positive width and may cross the date line; in that
  # case its east endpoint is numerically west of its west endpoint.  A single
  # meridian and the whole circle are deliberately kept as separate kinds so
  # that an item covering one longitude can never be mistaken for an item
  # covering all longitudes.
  class LongitudeInterval
    EPSILON = 1e-9

    attr_reader :west, :east, :kind

    class << self
      def arc(west, east)
        west = normalize_longitude(west)
        east = normalize_longitude(east)
        width = eastward_width(west, east)
        if width <= EPSILON || width >= 360 - EPSILON
          raise ArgumentError, 'an arc must have a positive width less than 360; ' \
                               'use point or full for these markers'
        end
        new(west, east, :arc)
      end

      def point(longitude)
        longitude = normalize_longitude(longitude)
        new(longitude, longitude, :point)
      end

      def full
        new(nil, nil, :full)
      end

      # Accepts an existing interval, [west, east], a longitude, or one of
      # the explicit markers:
      #
      #   {west: 170, east: -170}
      #   {point: 30}
      #   {full: true}
      def from(value)
        case value
        when LongitudeInterval
          value
        when Hash
          if value[:full] || value['full']
            full
          elsif value.key?(:point) || value.key?('point')
            point(value[:point] || value['point'])
          else
            west = value[:west] || value['west']
            east = value[:east] || value['east']
            arc(west, east)
          end
        when Array
          raise ArgumentError, 'longitude interval arrays need west and east' unless value.size == 2
          arc(value[0], value[1])
        when Numeric
          point(value)
        else
          if value.respond_to?(:sw) && value.respond_to?(:ne)
            arc(value.sw.lng, value.ne.lng)
          elsif value.respond_to?(:west) && value.respond_to?(:east)
            arc(value.west, value.east)
          elsif value.respond_to?(:longitude)
            point(value.longitude)
          else
            raise ArgumentError, "#{value.inspect} cannot be read as a longitude interval"
          end
        end
      end

      def normalize_longitude(value)
        longitude = value.to_f
        raise ArgumentError, 'longitude must be finite' unless longitude.finite?
        # Keep everything in [-180, 180) so 180 and -180 are the same meridian.
        ((longitude + 180) % 360) - 180
      end

      def eastward_width(west, east)
        (east - west) % 360
      end

      def longitude_equal?(one, other)
        delta = (normalize_longitude(one) - normalize_longitude(other)) % 360
        delta = 360 - delta if delta > 180
        delta.abs <= EPSILON
      end
    end

    def initialize(west, east, kind)
      @west = west
      @east = east
      @kind = kind
      freeze
    end

    def full?
      kind == :full
    end

    def point?
      kind == :point
    end

    def arc?
      kind == :arc
    end

    def meridian?
      point?
    end

    def width
      case kind
      when :full then 360.0
      when :point then 0.0
      else self.class.eastward_width(west, east)
      end
    end

    # True when every longitude in +other+ lies on this interval.  The
    # endpoints are inclusive because a box may be closed at both ends.
    def cover?(other)
      other = self.class.from(other)
      return true if full?
      return false if other.full?
      if point?
        return other.point? && LongitudeInterval.longitude_equal?(west, other.west)
      end

      return contains_longitude?(other.west) if other.point?

      # Measure the other arc linearly from this interval's west endpoint.
      # If it would run past the circle, it straddles the west meridian and
      # therefore cannot be contained by a non-full interval, even though
      # both of its endpoints individually lie inside.
      west_offset = offset_from_west(other.west)
      return false if west_offset > width + EPSILON
      west_offset + other.width <= width + EPSILON
    end
    alias contains? cover?

    def contains_longitude?(longitude)
      return true if full?
      longitude = self.class.normalize_longitude(longitude)
      return LongitudeInterval.longitude_equal?(west, longitude) if point?

      offset = offset_from_west(longitude)
      offset <= width + EPSILON
    end

    # Touching at an endpoint counts as touching: a delivery box may not
    # graze a forbidden band at all.
    def intersect?(other)
      other = self.class.from(other)
      return true if full? || other.full?

      if point?
        return other.contains_longitude?(west)
      elsif other.point?
        return contains_longitude?(other.west)
      end

      contains_longitude?(other.west) ||
        contains_longitude?(other.east) ||
        other.contains_longitude?(west) ||
        other.contains_longitude?(east)
    end
    alias intersects? intersect?

    def ==(other)
      other.is_a?(LongitudeInterval) &&
        kind == other.kind &&
        west == other.west &&
        east == other.east
    end
    alias eql? ==

    def hash
      [kind, west, east].hash
    end

    def to_a
      case kind
      when :full then []
      when :point then [west]
      else [west, east]
      end
    end

    def to_h
      case kind
      when :full then { kind: :full, width: 360.0 }
      when :point then { kind: :point, longitude: west, width: 0.0 }
      else { kind: :arc, west: west, east: east, width: width }
      end
    end

    def to_s
      case kind
      when :full then 'full longitude'
      when :point then "meridian #{west}"
      else "#{west} east to #{east}"
      end
    end

    private

    def offset_from_west(longitude)
      offset = self.class.eastward_width(west, self.class.normalize_longitude(longitude))
      offset = 0.0 if offset >= 360 - EPSILON
      offset
    end
  end
end
