require "json"

module Geocoder
  ##
  # Offline backfill of stop coordinates from short candidate lists.
  #
  # A route is an ordered list of stops. Each stop belongs to a real
  # workstation (identified by +workstation_id+, not by its display name) and
  # carries a short list of possible coordinates. Every stop at the same
  # workstation must use the same coordinate. Consecutive stops are linked by
  # approved maximum distances in kilometres, measured with
  # Geocoder::Calculations.distance_between(..., :units => :km).
  #
  # The solver is deliberately offline: it only reads the candidate table
  # supplied to it and never calls a geocoding service.
  #
  # Example:
  #
  #   result = Geocoder::RouteBackfill.load("route.json")
  #   result.feasible?       # => true
  #   result.backfill        # stops whose coordinate is unique in every
  #                          # complete itinerary
  #   result.itineraries     # up to two complete itineraries for review
  #   result.conflict        # when infeasible: minimal conflicting segments
  #                          # and the workstation(s) involved
  #
  class RouteBackfill
    class InvalidInput < ArgumentError; end

    DISTANCE_EPSILON = 1e-9
    REVIEW_LIMIT = 2

    Stop = Struct.new(:stop_id, :workstation_id, :name, :candidates) do
      def to_h
        {
          "stop_id" => stop_id,
          "workstation_id" => workstation_id,
          "name" => name,
          "candidates" => candidates
        }
      end
    end

    Segment = Struct.new(:from_stop_id, :to_stop_id, :max_km) do
      def to_h
        {
          "from" => from_stop_id,
          "to" => to_stop_id,
          "max_km" => max_km
        }
      end
    end

    class Result
      attr_reader :feasible, :stops, :segments, :backfill, :unresolved,
                  :itineraries, :conflict, :possible_values

      def initialize(feasible:, stops:, segments:, backfill:, unresolved:,
                     itineraries:, conflict:, possible_values:)
        @feasible = feasible
        @stops = stops
        @segments = segments
        @backfill = backfill
        @unresolved = unresolved
        @itineraries = itineraries
        @conflict = conflict
        @possible_values = possible_values
      end

      def feasible?
        @feasible
      end

      alias confirmed backfill

      def review_itineraries
        @itineraries
      end

      ##
      # JSON-friendly representation, including the normalized source records
      # used to produce the answer.
      #
      def to_h
        {
          "feasible" => feasible?,
          "stops" => @stops.map(&:to_h),
          "segments" => @segments.map(&:to_h),
          "source" => {
            "stops" => @stops.map(&:to_h),
            "segments" => @segments.map(&:to_h)
          },
          "backfill" => @backfill,
          "unresolved" => @unresolved,
          "itineraries" => @itineraries,
          "conflict" => @conflict,
          "possible_values" => @possible_values
        }
      end

      ##
      # UTF-8 CSV table containing only the coordinates that are identical in
      # every complete itinerary. Ambiguous stops are intentionally left out
      # and are available through +review_csv+.
      #
      def backfill_csv
        require "csv"
        CSV.generate do |csv|
          csv << %w[stop_id workstation_id name latitude longitude]
          @backfill.each do |row|
            csv << [row["stop_id"], row["workstation_id"], row["name"],
                    row["latitude"], row["longitude"]]
          end
        end
      end

      ##
      # UTF-8 CSV table with the complete itineraries kept for review.
      #
      def review_csv
        require "csv"
        CSV.generate do |csv|
          csv << %w[itinerary stop_id workstation_id name latitude longitude]
          @itineraries.each do |itinerary|
            itinerary["stops"].each do |row|
              csv << [itinerary["number"], row["stop_id"], row["workstation_id"],
                      row["name"], row["latitude"], row["longitude"]]
            end
          end
        end
      end
    end

    ##
    # Read a JSON candidate table and solve it.
    #
    def self.load(path)
      data = JSON.parse(File.read(path))
      unless data.is_a?(Hash)
        raise InvalidInput, "route table must be a JSON object"
      end
      solve(
        :stops => fetch_field(data, :stops),
        :segments => fetch_field(data, :segments)
      )
    rescue JSON::ParserError => e
      raise InvalidInput, "invalid JSON: #{e.message}"
    end

    ##
    # Build and solve a candidate table.
    #
    # +stops+ is an ordered array. +segments+ holds the approved maximum
    # spherical distances in kilometres for the pairs of stops it names.
    #
    def self.solve(stops:, segments:)
      new(stops, segments).solve
    end

    def self.distance_km(first, second)
      Geocoder::Calculations.distance_between(first, second, :units => :km)
    end

    class << self
      def fetch_field(hash, *names)
        names.each do |name|
          [name, name.to_s, name.to_sym].uniq.each do |key|
            return hash[key] if hash.key?(key)
          end
        end
        nil
      end
      public :fetch_field
    end

    def initialize(stops, segments)
      @stops = normalize_stops(stops)
      @segments = normalize_segments(segments)
      build_workstations
    end

    ##
    # Solve the candidate table. Returns a Result.
    #
    def solve
      if @domains.any? { |_ws, values| values.empty? }
        return infeasible_result
      end

      possible = feasible_values
      if @workstation_order.any? { |ws| possible[ws].empty? }
        return infeasible_result
      end

      assignments = solver_for(@segments).solve_up_to(REVIEW_LIMIT)
      if assignments.empty?
        return infeasible_result
      end

      ambiguous = @workstation_order.select { |ws| possible[ws].size > 1 }
      unless ambiguous.empty?
        review_station = ambiguous.min_by do |ws|
          @workstation_order.index(ws)
        end
        values = possible[review_station]
        witnesses = [
          solver_for(@segments).solve_one(review_station => values.first),
          solver_for(@segments).solve_one(review_station => values[1])
        ].compact
        assignments = witnesses unless witnesses.size < 2
      end

      backfill = []
      unresolved = []
      @stops.each do |stop|
        values = possible[stop.workstation_id]
        if values.size == 1
          latitude, longitude = values.first
          backfill << {
            "stop_id" => stop.stop_id,
            "workstation_id" => stop.workstation_id,
            "name" => stop.name,
            "latitude" => latitude,
            "longitude" => longitude
          }
        else
          unresolved << {
            "stop_id" => stop.stop_id,
            "workstation_id" => stop.workstation_id,
            "name" => stop.name,
            "candidates" => values.map { |lat, lon|
              {"latitude" => lat, "longitude" => lon}
            }
          }
        end
      end

      itineraries = assignments.each_with_index.map do |assignment, index|
        {
          "number" => index + 1,
          "stops" => itinerary_stops(assignment),
          "segments" => itinerary_segments(assignment)
        }
      end

      Result.new(
        :feasible => true,
        :stops => @stops,
        :segments => @segments,
        :backfill => backfill,
        :unresolved => unresolved,
        :itineraries => itineraries,
        :conflict => nil,
        :possible_values => possible
      )
    end

    private

    def infeasible_result
      Result.new(
        :feasible => false,
        :stops => @stops,
        :segments => @segments,
        :backfill => [],
        :unresolved => [],
        :itineraries => [],
        :conflict => conflict_report,
        :possible_values => @domains
      )
    end

    ##
    # Candidate coordinates that take part in at least one complete itinerary.
    # A coordinate is kept for a workstation only if pinning it still leaves
    # a solution.
    #
    def feasible_values
      possible = {}
      @workstation_order.each do |ws|
        values = @domains[ws].select do |coordinates|
          !solver_for(@segments).solve_one(ws => coordinates).nil?
        end
        possible[ws] = values
      end
      possible
    end

    def itinerary_stops(assignment)
      @stops.map do |stop|
        latitude, longitude = assignment[stop.workstation_id]
        {
          "stop_id" => stop.stop_id,
          "workstation_id" => stop.workstation_id,
          "name" => stop.name,
          "latitude" => latitude,
          "longitude" => longitude
        }
      end
    end

    def itinerary_segments(assignment)
      limits = itinerary_limits
      segments = []
      @stops.each_cons(2) do |from_stop, to_stop|
        limit = limits[[from_stop.stop_id, to_stop.stop_id]]
        if limit.nil?
          limit = limits[[to_stop.stop_id, from_stop.stop_id]]
        end
        next if limit.nil?

        from = assignment[from_stop.workstation_id]
        to = assignment[to_stop.workstation_id]
        segments << {
          "from" => from_stop.stop_id,
          "to" => to_stop.stop_id,
          "max_km" => limit,
          "distance_km" => self.class.distance_km(from, to)
        }
      end
      segments
    end

    def normalize_stops(raw_stops)
      unless raw_stops.is_a?(Array) && !raw_stops.empty?
        raise InvalidInput, "stops must be a non-empty array"
      end

      seen = {}
      raw_stops.each_with_index.map do |raw, index|
        unless raw.is_a?(Hash)
          raise InvalidInput, "stop #{index} must be an object"
        end

        stop_id = field(raw, :stop_id, :stop_number, :stop_no, :stop,
                        :sequence, :seq, :id)
        if stop_id.nil? || stop_id.to_s.empty?
          raise InvalidInput, "stop #{index} is missing stop_id"
        end
        stop_id = stop_id.to_s
        if seen[stop_id]
          raise InvalidInput, "duplicate stop_id #{stop_id.inspect}"
        end
        seen[stop_id] = true

        workstation_id = field(raw, :workstation_id, :workstation_no,
                               :workstation_number, :workstation,
                               :station_id, :station_no, :site_id,
                               :site_no, :location_id)
        if workstation_id.nil? || workstation_id.to_s.empty?
          raise InvalidInput, "stop #{stop_id} is missing workstation_id"
        end

        Stop.new(
          stop_id,
          workstation_id.to_s,
          field(raw, :name, :stop_name),
          normalize_candidates(field(raw, :candidates, :coordinates,
                                     :possible_coordinates), stop_id)
        )
      end
    end

    def normalize_candidates(raw_candidates, stop_id)
      unless raw_candidates.is_a?(Array) && !raw_candidates.empty?
        raise InvalidInput, "stop #{stop_id} must have a non-empty candidates array"
      end

      candidates = raw_candidates.map do |candidate|
        case candidate
        when Array
          unless candidate.size == 2
            raise InvalidInput, "stop #{stop_id} has a candidate without two coordinates"
          end
          normalize_coordinates(candidate[0], candidate[1], stop_id)
        when Hash
          latitude = field(candidate, :latitude, :lat)
          longitude = field(candidate, :longitude, :lon, :lng)
          normalize_coordinates(latitude, longitude, stop_id)
        else
          raise InvalidInput, "stop #{stop_id} has an invalid candidate"
        end
      end

      seen = {}
      candidates.select { |coordinates| seen[coordinates] ? false : (seen[coordinates] = true) }
    end

    def normalize_coordinates(latitude, longitude, stop_id)
      latitude = numeric(latitude, "latitude", stop_id)
      longitude = numeric(longitude, "longitude", stop_id)
      unless latitude.between?(-90, 90)
        raise InvalidInput, "stop #{stop_id} has latitude outside -90..90"
      end
      unless longitude.between?(-180, 180)
        raise InvalidInput, "stop #{stop_id} has longitude outside -180..180"
      end
      [latitude, longitude]
    end

    def numeric(value, label, stop_id)
      return value.to_f if value.is_a?(Numeric)
      Float(value)
    rescue ArgumentError, TypeError
      raise InvalidInput, "stop #{stop_id} has a non-numeric #{label}"
    end

    def normalize_segments(raw_segments)
      unless raw_segments.is_a?(Array) && !raw_segments.empty?
        raise InvalidInput, "segments must be a non-empty array"
      end

      stop_ids = @stops.map(&:stop_id)
      raw_segments.each_with_index.map do |raw, index|
        unless raw.is_a?(Hash)
          raise InvalidInput, "segment #{index} must be an object"
        end

        from = field(raw, :from, :from_stop_id, :start, :start_stop_id, :a)
        to = field(raw, :to, :to_stop_id, :end, :end_stop_id, :b)
        if from.nil? || to.nil?
          raise InvalidInput, "segment #{index} is missing from/to stop ids"
        end
        from = from.to_s
        to = to.to_s
        unless stop_ids.include?(from) && stop_ids.include?(to)
          raise InvalidInput, "segment #{index} references an unknown stop"
        end

        max_km = field(raw, :max_km, :max_distance_km, :approved_max_km,
                       :distance_km, :limit_km)
        max_km = numeric(max_km, "max distance", "segment #{index}")
        if max_km < 0
          raise InvalidInput, "segment #{index} has a negative max distance"
        end

        Segment.new(from, to, max_km)
      end
    end

    def build_workstations
      @stops_by_id = {}
      @stops_by_workstation = {}
      @workstation_order = []

      @stops.each do |stop|
        @stops_by_id[stop.stop_id] = stop
        unless @stops_by_workstation.key?(stop.workstation_id)
          @stops_by_workstation[stop.workstation_id] = []
          @workstation_order << stop.workstation_id
        end
        @stops_by_workstation[stop.workstation_id] << stop
      end

      @domains = {}
      @workstation_order.each do |ws|
        stops = @stops_by_workstation[ws]
        domain = stops.first.candidates
        stops.drop(1).each { |stop| domain = domain & stop.candidates }
        @domains[ws] = domain
      end
    end

    ##
    # Approved limits may be given either for every consecutive pair of stops
    # (the normal case) or for explicit pairs. Missing consecutive limits are
    # not invented; they simply do not constrain the route.
    #
    def itinerary_limits
      @itinerary_limits ||= begin
        limits = {}
        @segments.each do |segment|
          key = [segment.from_stop_id, segment.to_stop_id]
          existing = limits[key]
          limits[key] = existing.nil? ? segment.max_km :
                                        [existing, segment.max_km].min
        end
        limits
      end
    end

    ##
    # A workstation appears as a variable in the solver even when it has one
    # candidate. Segments are constraints between workstation variables.
    #
    class Solver
      def initialize(domains, order, segments, stops_by_id)
        @domains = domains
        @order = order
        @order_index = {}
        order.each_with_index { |ws, index| @order_index[ws] = index }
        @neighbors = Hash.new { |hash, key| hash[key] = {} }
        @neighbor_limits = Hash.new { |hash, key| hash[key] = {} }

        segments.each do |segment|
          from = stops_by_id.fetch(segment.from_stop_id).workstation_id
          to = stops_by_id.fetch(segment.to_stop_id).workstation_id
          next if from == to
          add_neighbor(from, to, segment.max_km)
          add_neighbor(to, from, segment.max_km)
        end
      end

      ##
      # Find one complete assignment, optionally pinning some workstations to
      # a particular coordinate. Returns a Hash of workstation_id => [lat,lon].
      #
      def solve_one(pins = {})
        domains = duplicate_domains
        pins.each do |ws, coordinates|
          return nil unless domains.key?(ws)
          return nil unless domains[ws].include?(coordinates)
          domains[ws] = [coordinates]
        end
        search(domains, {})
      end

      ##
      # Find up to +limit+ complete assignments.
      #
      def solve_up_to(limit)
        domains = duplicate_domains
        results = []
        collect(domains, {}, results, limit)
        results
      end

      private

      def duplicate_domains
        @domains.each_with_object({}) do |(ws, values), copy|
          copy[ws] = values
        end
      end

      def add_neighbor(from, to, max_km)
        existing = @neighbor_limits[from][to]
        @neighbor_limits[from][to] = existing.nil? ? max_km : [existing, max_km].min
        @neighbors[from][to] = true
      end

      def search(domains, assignment)
        return assignment.dup if assignment.size == domains.size

        ws = select_workstation(domains, assignment)
        return nil if ws.nil?
        return nil if domains[ws].empty?

        domains[ws].each do |coordinates|
          next unless consistent?(ws, coordinates, assignment)

          next_domains = domains.dup
          next_domains[ws] = [coordinates]
          next unless forward_check(ws, coordinates, next_domains, assignment)

          assignment[ws] = coordinates
          result = search(next_domains, assignment)
          return result if result
          assignment.delete(ws)
        end

        nil
      end

      def collect(domains, assignment, results, limit)
        if assignment.size == domains.size
          results << assignment.dup
          return results.size >= limit
        end

        ws = select_workstation(domains, assignment)
        return false if ws.nil? || domains[ws].empty?

        domains[ws].each do |coordinates|
          next unless consistent?(ws, coordinates, assignment)

          next_domains = domains.dup
          next_domains[ws] = [coordinates]
          next unless forward_check(ws, coordinates, next_domains, assignment)

          assignment[ws] = coordinates
          stop = collect(next_domains, assignment, results, limit)
          assignment.delete(ws)
          return true if stop
        end

        false
      end

      def select_workstation(domains, assignment)
        unassigned = @order.reject { |ws| assignment.key?(ws) }
        unassigned.min_by do |ws|
          [domains[ws].size, -@neighbors[ws].size, @order_index[ws]]
        end
      end

      def consistent?(ws, coordinates, assignment)
        @neighbors[ws].each_key do |other|
          next unless assignment.key?(other)
          return false unless within_limit?(coordinates, assignment[other], ws, other)
        end
        true
      end

      def forward_check(ws, coordinates, domains, assignment)
        @neighbors[ws].each_key do |other|
          next if assignment.key?(other)

          domains[other] = domains[other].select do |other_coordinates|
            within_limit?(coordinates, other_coordinates, ws, other)
          end
          return false if domains[other].empty?
        end
        true
      end

      def within_limit?(first, second, from, to)
        limit = @neighbor_limits[from][to]
        distance_between(first, second) <= limit + RouteBackfill::DISTANCE_EPSILON
      end

      def distance_between(first, second)
        Geocoder::Calculations.distance_between(
          first, second, :units => :km
        )
      end
    end

    def solver_for(segments)
      Solver.new(@domains, @workstation_order, segments, @stops_by_id)
    end

    ##
    # Produce a small unsatisfiable core plus the segments that occur in
    # every core. A segment belongs to every core exactly when removing it
    # makes the table solvable; those are the segments that carry the common
    # conflict. Segments are the approved route constraints, and workstations
    # are taken from the original stop records (never from stop names).
    #
    def conflict_report
      empty_workstations = @workstation_order.select { |ws| @domains[ws].empty? }

      core = minimal_conflict
      common = @segments.select do |segment|
        trial = @segments.reject { |candidate| candidate.equal?(segment) }
        !solver_for(trial).solve_one.nil?
      end

      involved = []
      core.each do |segment|
        [segment.from_stop_id, segment.to_stop_id].each do |stop_id|
          ws = @stops_by_id.fetch(stop_id).workstation_id
          involved << ws unless involved.include?(ws)
        end
      end
      empty_workstations.each do |ws|
        involved << ws unless involved.include?(ws)
      end

      conflict_stop_ids = []
      (core + common).each do |segment|
        conflict_stop_ids << segment.from_stop_id
        conflict_stop_ids << segment.to_stop_id
      end
      conflict_stop_ids.uniq!
      repeated = involved.select do |ws|
        @stops_by_workstation[ws].size > 1 &&
          @stops_by_workstation[ws].any? { |stop| conflict_stop_ids.include?(stop.stop_id) }
      end

      {
        "reason" => empty_workstations.empty? ? "no_feasible_itinerary" :
                    "no_common_candidate_for_workstation",
        "segments" => core.map(&:to_h),
        "common_segments" => common.map(&:to_h),
        "workstations" => involved,
        "repeated_workstations" => repeated,
        "workstation_names" => workstation_names(involved),
        "conflicting_workstations" => workstation_details(involved)
      }
    end

    ##
    # Delete segments one at a time while the table stays unsolvable. The
    # result is an irreducible set: removing any remaining segment makes the
    # table solvable.
    #
    def minimal_conflict
      return [] if @domains.any? { |_ws, values| values.empty? }

      core = @segments.dup
      index = 0
      while index < core.length
        trial = core[0...index] + core[(index + 1)..-1]
        if solver_for(trial).solve_one.nil?
          core = trial
        else
          index += 1
        end
      end
      core
    end

    def workstation_details(workstations)
      workstations.map do |ws|
        stop = @stops_by_workstation[ws].first
        {
          "workstation_id" => ws,
          "name" => stop.name,
          "stop_ids" => @stops_by_workstation[ws].map(&:stop_id),
          "candidates" => @domains[ws].map { |lat, lon|
            {"latitude" => lat, "longitude" => lon}
          },
          "stops" => @stops_by_workstation[ws].map(&:to_h)
        }
      end
    end

    def workstation_names(workstations)
      workstations.each_with_object({}) do |ws, names|
        stop = @stops_by_workstation[ws].first
        names[ws] = stop.name unless stop.name.nil?
      end
    end

    def field(hash, *names)
      self.class.fetch_field(hash, *names)
    end
  end

  # Short alias for callers that prefer Geocoder::Backfill.
  Backfill = RouteBackfill
end
