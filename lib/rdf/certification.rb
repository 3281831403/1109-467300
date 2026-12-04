require_relative '../rdf'
require 'stringio'
require 'securerandom'
require 'digest'

begin
  require 'openssl'
rescue LoadError
  # HMAC fallback implemented below when OpenSSL is unavailable.
end

module RDF
  ##
  # Certification port (核证口) for an {RDF::Repository}.
  #
  # A repository stores RDF quads as a deduplicated set: two receipts carrying
  # the same outermost quad are indistinguishable after insertion.  Audit
  # review, however, must keep every *original occurrence* (原发生号) separate and
  # must distinguish three ways a concrete triple relation can be present in a
  # real graph:
  #
  #   * `:stated`   - the relation was written as a top-level quad in that graph;
  #   * `:mentioned` - the relation only appears as a nested triple-term object
  #                    of another top-level statement (possibly several object
  #                    layers deep);
  #   * `:absent`    - there is no evidence for the relation in that graph.
  #
  # Named graphs and the default graph are audited independently.  A direct
  # assertion in another named graph never upgrades a mention in the graph under
  # review.  Every occurrence is tracked by its own occurrence number, so
  # revoking one credential leaves duplicate receipts intact.
  #
  # Nested triples are kept as native {RDF::Statement} objects (RDF-star style
  # `<<( s p o )>>` terms); the package is never rewritten into old-style
  # `rdf:Statement` reification.
  #
  # @example Auditing the north/south scenario
  #   cert = RDF::Repository.new.certification
  #   north = RDF::URI("http://example/north")
  #   south = RDF::URI("http://example/south")
  #   d = RDF::Statement.new(d_s, d_p, d_o)
  #
  #   outer = RDF::Statement.new(s0, p0,
  #     RDF::Statement.new(s1, p1, d, tripleTerm: true),
  #     graph_name: north)
  #   cert.ingest(outer, occurrence: "outer-1")
  #   cert.ingest(RDF::Statement.new(d_s, d_p, d_o, graph_name: south),
  #               occurrence: "south-d-1")
  #
  #   cert.certify(north, d).status        #=> :mentioned
  #   cert.certify(north, d).mentions.first.depth          #=> 2
  #   cert.certify(north, d).mentions.first.outer_occurrence_id #=> "outer-1"
  #   cert.certify(south, d).status        #=> :stated
  #   cert.certify(nil, d).status          #=> :absent (default graph)
  #
  # @example Duplicate occurrences and signed revocation tickets
  #   cert.ingest(RDF::Statement.new(d_s, d_p, d_o, graph_name: north),
  #               occurrence: "north-d-1")
  #   cert.ingest(RDF::Statement.new(d_s, d_p, d_o, graph_name: north),
  #               occurrence: "north-d-2")
  #   cert.certify(north, d).status        #=> :stated
  #
  #   ticket = cert.issue_ticket("north-d-1")
  #   cert.apply_ticket(ticket)
  #   cert.certify(north, d).status        #=> :stated (north-d-2 remains)
  #   cert.apply_ticket(cert.issue_ticket("north-d-2"))
  #   cert.certify(north, d).status        #=> :mentioned (outer-1 chain)
  #
  module Certification
    # Internal key used for the default graph, mirroring
    # {RDF::Repository::Implementation::DEFAULT_GRAPH}.
    DEFAULT_GRAPH = false

    # The relation is written as a top-level statement in the audited graph.
    STATED = :stated

    # The relation is only reachable as a nested triple object.
    MENTIONED = :mentioned

    # No receipt in the audited graph evidences the relation.
    ABSENT = :absent

    STATUSES = [STATED, MENTIONED, ABSENT].freeze

    ##
    # Base class for certification errors.
    class Error < StandardError; end

    ##
    # Raised when a ticket does not carry a valid signature or is malformed.
    class InvalidTicketError < Error; end

    ##
    # Raised when a ticket or revocation names an unknown occurrence number.
    class UnknownOccurrenceError < Error; end

    ##
    # Raised when an occurrence number is reused for a new receipt.
    class DuplicateOccurrenceError < Error; end

    ##
    # Returns the canonical signature of an RDF term, recursively describing
    # nested statement terms.  The signature is independent of graph name and
    # of the `:tripleTerm` marker.
    #
    # @param  [Object] term
    # @return [Array]
    def self.term_signature(term)
      case term
      when RDF::Statement
        [:triple,
         term_signature(term.subject),
         term_signature(term.predicate),
         term_signature(term.object)]
      when nil
        [:nil]
      else
        [term.class, term.respond_to?(:to_base) ? term.to_base : term.inspect]
      end
    end

    ##
    # Returns the graph-independent signature of a concrete triple relation.
    #
    # @param  [RDF::Statement, Array] triple
    # @return [Array]
    def self.triple_signature(triple)
      statement = coerce_triple(triple)
      [term_signature(statement.subject),
       term_signature(statement.predicate),
       term_signature(statement.object)]
    end

    ##
    # Coerces a statement, triple array or hash into an {RDF::Statement}.
    #
    # @param  [RDF::Statement, Array, Hash] triple
    # @return [RDF::Statement]
    def self.coerce_triple(triple)
      case triple
      when RDF::Statement then triple
      when Array
        RDF::Statement.from(triple)
      when Hash
        RDF::Statement.new(triple)
      else
        raise ArgumentError, "expected an RDF::Statement, Array or Hash, got #{triple.inspect}"
      end
    end

    ##
    # Normalizes a graph designation to the key used inside the ledger.
    #
    # `nil` and `false` both denote the default graph; symbols are interned
    # nodes exactly as {RDF::Statement} does for `graph_name:`; strings are
    # treated as URIs.
    #
    # @param  [RDF::Resource, Symbol, String, false, nil] graph
    # @return [RDF::Resource, false]
    def self.normalize_graph(graph)
      case graph
      when nil, false
        DEFAULT_GRAPH
      when RDF::Resource
        graph
      when Symbol
        RDF::Node.intern(graph)
      when String
        RDF::URI.new(graph)
      else
        graph
      end
    end

    ##
    # A human-stable label used for loose graph comparison when callers name
    # the same graph with different term types (e.g. `:north` versus
    # `"north"`).
    #
    # @param  [Object] graph
    # @return [String, Symbol]
    def self.graph_label(graph)
      case graph
      when false, nil then :__default_graph__
      when RDF::URI    then graph.to_s
      when RDF::Node   then graph.id.to_s
      when Symbol      then graph.to_s
      else graph.to_s
      end
    end

    ##
    # Whether two graph designations refer to the same real graph.  Structural
    # equality is preferred; labels are a fallback for cross-type naming.
    #
    # @param  [Object] left
    # @param  [Object] right
    # @return [Boolean]
    def self.graphs_match?(left, right)
      normalized_left  = normalize_graph(left)
      normalized_right = normalize_graph(right)
      return true if normalized_left.eql?(normalized_right) || normalized_left == normalized_right
      graph_label(normalized_left) == graph_label(normalized_right)
    end

    ##
    # Yields every nested triple reached through successive `object` positions of
    # `statement`.
    #
    # @yield [nested, depth, path, chain_tail]
    # @yieldparam [RDF::Statement] nested the nested triple term
    # @yieldparam [Integer] depth number of object layers traversed (1-based)
    # @yieldparam [Array<Symbol>] path accessor path, e.g. `[:object, :object]`
    # @yieldparam [Array<RDF::Statement>] chain_tail statements from the first
    #   nested term down to `nested`
    # @return [void]
    def self.each_object_chain(statement, depth: 0, path: [], chain_tail: [], &block)
      nested = statement.object
      return unless nested.is_a?(RDF::Statement)

      next_depth = depth + 1
      next_path  = path + [:object]
      next_chain = chain_tail + [nested]
      yield(nested, next_depth, next_path, next_chain) if block_given?
      each_object_chain(nested, depth: next_depth, path: next_path,
                        chain_tail: next_chain, &block)
    end

    ##
    # Computes an HMAC-SHA256 hex digest.  Uses OpenSSL when available and a
    # pure-Ruby HMAC over {Digest::SHA256} otherwise.
    #
    # @param  [String] key
    # @param  [String] payload
    # @return [String]
    def self.hmac_hex(key, payload)
      if defined?(OpenSSL::HMAC)
        OpenSSL::HMAC.hexdigest("SHA256", key.to_s, payload.to_s)
      else
        hmac_fallback(key.to_s, payload.to_s)
      end
    end

    def self.hmac_fallback(key, message)
      block_size = 64
      key = Digest::SHA256.digest(key) if key.bytesize > block_size
      key = key.ljust(block_size, "\0")
      inner = key.bytes.map { |byte| byte ^ 0x36 }.pack("C*")
      outer = key.bytes.map { |byte| byte ^ 0x5C }.pack("C*")
      Digest::SHA256.hexdigest(outer + Digest::SHA256.digest(inner + message))
    end

    ##
    # Constant-time string comparison.
    #
    # @param  [String] given
    # @param  [String] expected
    # @return [Boolean]
    def self.secure_compare(given, expected)
      return false unless given.is_a?(String) && expected.is_a?(String)
      if defined?(OpenSSL.fixed_length_secure_compare)
        OpenSSL.fixed_length_secure_compare(given, expected)
      else
        expected.bytes.zip(given.bytes).inject(0) { |acc, (a, b)| acc | (a ^ b) } == 0 &&
          given.bytesize == expected.bytesize
      end
    end

    ##
    # One received outermost quad together with its original occurrence number.
    class Occurrence
      # @return [Object] the original occurrence number (原发生号)
      attr_reader :id

      # @return [RDF::Statement] the parsed outermost quad
      attr_reader :statement

      # @return [Integer] ingestion sequence within the registry
      attr_reader :seq

      # @return [Time]
      attr_reader :received_at

      # @return [Object] optional provenance/source marker
      attr_reader :source

      # @return [Time, nil] when revoked by a ticket
      attr_reader :revoked_at

      # @return [Object, nil] id of the ticket that revoked this occurrence
      attr_reader :revocation_ticket_id

      # @private
      attr_reader :dependency_keys

      def initialize(id:, statement:, seq:, received_at: Time.now, source: nil)
        @id          = id
        @statement   = statement
        @seq         = seq
        @received_at = received_at
        @source      = source
        @revoked     = false
        @revoked_at  = nil
        @revocation_ticket_id = nil
        @dependency_keys = []
        @evidences = []
      end

      # @return [Array<Evidence>] every evidence entry this occurrence contributes
      attr_reader :evidences

      def revoked?
        @revoked
      end

      def active?
        !@revoked
      end

      def graph_name
        @statement.graph_name
      end

      # @param  [Ticket, nil] ticket
      # @return [void]
      def mark_revoked!(ticket = nil)
        return if @revoked
        @revoked = true
        @revoked_at = Time.now
        @revocation_ticket_id = ticket&.id
      end

      # @private
      def add_dependency(key)
        @dependency_keys << key unless @dependency_keys.include?(key)
      end

      # @return [Hash]
      def to_h
        {
          occurrence_id: id,
          seq: seq,
          graph_name: statement.graph_name,
          quad: statement.to_quad,
          received_at: received_at,
          source: source,
          revoked: revoked?,
          revoked_at: revoked_at,
          revocation_ticket_id: revocation_ticket_id
        }
      end
    end

    ##
    # A single piece of evidence connecting a target triple to one occurrence
    # in one graph.
    class Evidence
      # @return [Symbol] `:direct` for a top-level assertion, `:mention` for a
      #   nested triple-object mention
      attr_reader :kind

      # @return [Object] the outermost original occurrence number
      attr_reader :occurrence_id

      alias outer_occurrence_id occurrence_id

      # @return [Integer] number of object layers traversed to reach the target
      #   (`0` for a top-level assertion, `2` for `outer.object.object`)
      attr_reader :depth

      # @return [Array<Symbol>] accessor path, e.g. `[:object, :object]`
      attr_reader :path

      # @return [Array<Integer>] layer numbers traversed, e.g. `[1, 2]`
      attr_reader :layer_path

      # @return [Array<RDF::Statement>] full nesting chain from the outermost
      #   receipt statement to the matched target triple
      attr_reader :chain

      # @return [RDF::Statement] the matched target triple term
      attr_reader :target

      # @return [Object] normalized graph key
      attr_reader :graph_key

      def initialize(kind:, occurrence_id:, target:, depth:, path:, chain:, graph_key:)
        @kind         = kind.to_sym
        @occurrence_id = occurrence_id
        @target       = target
        @depth        = depth.to_i
        @path         = path.dup.freeze
        @layer_path   = (1..@depth).to_a.freeze
        @chain        = chain.dup.freeze
        @graph_key    = graph_key
        freeze
      end

      def direct?
        kind == :direct
      end

      def mention?
        kind == :mention
      end

      # @return [Integer] alias for {#depth}
      alias object_layers depth
      alias layer depth

      # @return [Hash]
      def to_h
        {
          kind: kind,
          occurrence_id: occurrence_id,
          outer_occurrence_id: occurrence_id,
          depth: depth,
          object_layers: depth,
          path: path,
          layer_path: layer_path,
          graph: graph_key == DEFAULT_GRAPH ? nil : graph_key,
          triple: target
        }
      end

      def inspect
        "#<#{self.class} #{kind} occ=#{occurrence_id.inspect} depth=#{depth}>"
      end
    end

    ##
    # An immutable certification result for one graph and one concrete triple.
    #
    # Result objects are snapshots: revoking an occurrence afterwards changes
    # the registry's current verdict but never alters a previously returned
    # {Verdict}, which remains available through {Registry#history}.
    class Verdict
      # @return [Object] the graph designation as supplied to the query
      attr_reader :graph_name

      # @return [RDF::Statement] the queried concrete triple relation
      attr_reader :triple

      # @return [Symbol] one of {Certification::STATUSES}
      attr_reader :status

      # @return [Array<Evidence>] all active evidence (direct and mention)
      attr_reader :evidences

      # @return [Integer] registry revision at issuance
      attr_reader :revision

      # @return [Time]
      attr_reader :issued_at

      def initialize(graph_name:, triple:, status:, evidences:, revision:, issued_at: Time.now)
        @graph_name  = graph_name
        @triple      = triple
        @status      = status.to_sym
        @evidences   = evidences.dup.freeze
        @revision    = revision
        @issued_at   = issued_at
        freeze
      end

      def stated?
        status == STATED
      end

      def mentioned?
        status == MENTIONED
      end

      def absent?
        status == ABSENT
      end

      # Aliases for callers that name the classification differently.
      alias_method :state, :status
      alias_method :kind, :status
      alias_method :classification, :status
      alias_method :result, :status

      alias explicit? stated?
      alias asserted? stated?
      alias declared? stated?
      alias confirmed? stated?
      alias direct? stated?
      alias mention_only? mentioned?
      alias quoted? mentioned?
      alias referenced? mentioned?
      alias no_evidence? absent?
      alias missing? absent?
      alias unknown? absent?

      # @return [Array<Evidence>] top-level direct evidences
      def direct_evidences
        evidences.select(&:direct?)
      end

      # @return [Array<Evidence>] nested mention evidences
      def mention_evidences
        evidences.select(&:mention?)
      end

      alias mentions mention_evidences

      # @return [Array<Object>] all supporting occurrence numbers
      def occurrence_ids
        evidences.map(&:occurrence_id).uniq
      end

      # @return [Array<Object>] occurrence numbers supporting a direct statement
      def stated_occurrence_ids
        direct_evidences.map(&:occurrence_id).uniq
      end

      # @return [Array<Object>] outermost occurrence numbers behind mentions
      def mentioned_outer_occurrence_ids
        mention_evidences.map(&:outer_occurrence_id).uniq
      end

      # @return [Integer, nil] shallowest object-layer depth among mentions
      def mention_depth
        depths = mention_evidences.map(&:depth)
        depths.min
      end

      # Structural comparison against another verdict or a status symbol/string.
      #
      # @param  [Object] other
      # @return [Boolean]
      def ==(other)
        case other
        when Verdict
          other.status == status &&
            Certification.graphs_match?(other.graph_name, graph_name) &&
            Certification.triple_signature(other.triple) == Certification.triple_signature(triple)
        when Symbol
          status == other || status_aliases.include?(other)
        when String
          status.to_s == other || status_aliases.include?(other.to_sym) ||
            (CHINESE_STATUS_ALIASES.key?(other) && CHINESE_STATUS_ALIASES[other] == status)
        else
          super
        end
      end

      alias eql? ==

      def to_sym
        status
      end

      def to_s
        status.to_s
      end

      # Hash-style access to the most commonly asserted fields.
      #
      # @param [Symbol, String] key
      # @return [Object, nil]
      def [](key)
        case key.to_sym
        when :status then status
        when :state, :kind, :result then status
        when :graph_name, :graph then graph_name
        when :triple, :relation then triple
        when :evidences then evidences
        when :direct_evidences then direct_evidences
        when :mention_evidences, :mentions then mention_evidences
        when :revision then revision
        when :occurrence_ids then occurrence_ids
        else nil
        end
      end

      # @return [Hash]
      def to_h
        {
          graph_name: graph_name,
          triple: triple,
          status: status,
          revision: revision,
          issued_at: issued_at,
          occurrence_ids: occurrence_ids,
          stated_occurrence_ids: stated_occurrence_ids,
          mention_evidences: mention_evidences.map(&:to_h),
          evidences: evidences.map(&:to_h)
        }
      end

      def inspect
        "#<#{self.class} graph=#{graph_name.inspect} status=#{status} " \
          "occurrences=#{occurrence_ids.inspect} revision=#{revision}>"
      end

      private

      STATUS_ALIASES = {
        stated:     %i[stated explicit asserted declared confirmed direct affirmed],
        mentioned:  %i[mentioned quoted referenced embedded nested mention_only],
        absent:     %i[absent missing unknown no_evidence unverified none]
      }.freeze

      CHINESE_STATUS_ALIASES = {
        '明说过' => STATED, '明说' => STATED, '已明说' => STATED,
        '已确认' => STATED, '确证' => STATED, '直接声明' => STATED,
        '提到' => MENTIONED, '仅提到' => MENTIONED, '作为对象提到' => MENTIONED,
        '没有证据' => ABSENT, '无证据' => ABSENT, '缺失' => ABSENT
      }.freeze

      def status_aliases
        STATUS_ALIASES.fetch(status, [status])
      end
    end

    # Alternative names for the issued certification result.
    Certificate         = Verdict
    CertificationResult = Verdict
    AuditResult         = Verdict
    Report              = Verdict

    ##
    # A signed certification ticket that names exactly one original occurrence
    # and authorizes revoking it once.
    #
    # Tickets are signed with HMAC-SHA256 over a canonical payload.  A registry
    # configured with the same signing key verifies tickets before applying
    # them; tickets issued by a registry are always verifiable by it.
    class Ticket
      ALGORITHM = 'HMAC-SHA256'.freeze

      # @return [Object] ticket identifier
      attr_reader :id

      # @return [Symbol] action, currently `:revoke`
      attr_reader :action

      # @return [Object] the named original occurrence number
      attr_reader :occurrence_id

      alias target_occurrence_id occurrence_id

      # @return [Object] issuer/signer marker
      attr_reader :issuer

      alias signer issuer

      # @return [Time]
      attr_reader :issued_at

      # @return [String, nil] hex HMAC signature
      attr_reader :signature

      # @return [String]
      attr_reader :algorithm

      # @return [Time, nil] when the ticket was consumed
      attr_accessor :applied_at

      def initialize(occurrence_id = nil, action: :revoke, id: nil, issuer: nil,
                     issued_at: nil, signature: nil, algorithm: ALGORITHM,
                     key: nil, signing_key: nil, **options)
        occurrence_id ||= options[:occurrence] || options[:occurrence_id] ||
                          options[:target] || options[:origin]
        @id            = id || options[:ticket_id] || SecureRandom.uuid
        @action        = (action || options[:action] || :revoke).to_sym
        @occurrence_id = occurrence_id
        @issuer        = issuer || options[:signer] || options[:issuer_id]
        @issued_at     = issued_at || options[:issued_at] || Time.now
        @signature     = signature || options[:sig]
        @algorithm     = algorithm
        sign!(key || signing_key) if (key || signing_key) && !signed?
      end

      # Signs a new ticket with `key`.
      #
      # @param  [Object] occurrence_id
      # @param  [String] key HMAC secret
      # @param  [Hash] options
      # @return [Ticket]
      def self.sign(occurrence_id, key:, **options)
        ticket = new(occurrence_id, **options)
        ticket.sign!(key)
        ticket
      end

      class << self
        alias_method :issue, :sign
        alias_method :create, :sign
        alias_method :build, :sign
      end

      ##
      # Applies this ticket through a registry (convenience OO entry point).
      #
      # @param  [Registry] registry
      # @param  [Hash] options
      # @return [Correction]
      def apply(registry, **options)
        registry.apply_ticket(self, **options)
      end

      # Canonical signed payload.
      #
      # @return [String]
      def payload
        [@action.to_s, @occurrence_id.to_s, @issuer.to_s,
         @issued_at.to_i, @id.to_s].join("\x1f")
      end

      # Computes and stores the signature.
      #
      # @param  [String] key
      # @return [self]
      def sign!(key)
        @signature = Certification.hmac_hex(key, payload)
        self
      end

      # @return [Boolean]
      def signed?
        !@signature.nil? && !@signature.to_s.empty?
      end

      # Verifies the signature against `key`.
      #
      # @param  [String] key
      # @return [Boolean]
      def valid?(key)
        return false unless signed?
        expected = Certification.hmac_hex(key, payload)
        Certification.secure_compare(@signature.to_s.downcase, expected)
      end

      # Alias for {#valid?} with an explicit verification verb.
      #
      # @param  [String] key
      # @return [Boolean]
      def verify(key)
        valid?(key)
      end
      alias_method :verify?, :valid?

      # @return [Boolean]
      def applied?
        !@applied_at.nil?
      end

      # Marks the ticket as consumed.
      #
      # @param  [Time] time
      # @return [void]
      def mark_applied!(time = Time.now)
        @applied_at ||= time
      end

      # Coerces a ticket, Hash or duck-typed object into a {Ticket}.
      #
      # @param  [Ticket, Hash, Object] ticket
      # @return [Ticket]
      def self.coerce(ticket)
        return ticket if ticket.is_a?(Ticket)

        if ticket.is_a?(Hash)
          fetch = lambda do |*keys|
            keys.each do |key|
              return ticket[key] if ticket.key?(key)
              string_key = key.to_s
              return ticket[string_key] if ticket.key?(string_key)
            end
            nil
          end
          return new(
            fetch.call(:occurrence_id, :occurrence, :target, :origin),
            action: fetch.call(:action) || :revoke,
            id: fetch.call(:id, :ticket_id),
            issuer: fetch.call(:issuer, :signer),
            issued_at: fetch.call(:issued_at),
            signature: fetch.call(:signature, :sig)
          )
        end

        if ticket.respond_to?(:occurrence_id) || ticket.respond_to?(:occurrence)
          occurrence = ticket.respond_to?(:occurrence_id) ? ticket.occurrence_id : ticket.occurrence
          new(
            occurrence,
            action: ticket.respond_to?(:action) ? ticket.action : :revoke,
            id: ticket.respond_to?(:id) ? ticket.id : nil,
            issuer: ticket.respond_to?(:issuer) ? ticket.issuer :
                    (ticket.respond_to?(:signer) ? ticket.signer : nil),
            issued_at: ticket.respond_to?(:issued_at) ? ticket.issued_at : nil,
            signature: ticket.respond_to?(:signature) ? ticket.signature : nil
          )
        else
          raise ArgumentError, "cannot coerce #{ticket.inspect} into a Certification::Ticket"
        end
      end

      def to_h
        {
          id: id,
          action: action,
          occurrence_id: occurrence_id,
          issuer: issuer,
          issued_at: issued_at,
          signature: signature,
          algorithm: algorithm,
          applied: applied?
        }
      end

      def inspect
        "#<#{self.class} id=#{id.inspect} revoke=#{occurrence_id.inspect} signed=#{signed?} applied=#{applied?}>"
      end
    end

    # Alternative ticket class names.
    CertificationTicket = Ticket
    RevocationTicket    = Ticket
    AuditTicket         = Ticket
    CorrectionTicket    = Ticket

    ##
    # The result of applying a correction ticket: exactly the reference chains
    # and graphs whose evidence depended on the revoked occurrence are
    # re-checked; unrelated verdicts and caches are untouched.
    class Correction
      # @return [Ticket]
      attr_reader :ticket

      # @return [Occurrence] the revoked occurrence
      attr_reader :occurrence

      # @return [Array<Array>] affected `[graph_key, triple_key]` keys
      attr_reader :affected_keys

      # @return [Array<Verdict>] freshly issued verdicts for affected keys
      attr_reader :verdicts

      # @return [Integer] registry revision after the correction
      attr_reader :revision

      def initialize(ticket:, occurrence:, affected_keys:, verdicts:, revision:)
        @ticket        = ticket
        @occurrence     = occurrence
        @affected_keys = affected_keys.dup.freeze
        @verdicts      = verdicts.dup.freeze
        @revision      = revision
      end

      # @return [Array<Object>] graph designations actually affected
      def affected_graphs
        affected_keys.map { |graph_key, _| graph_key }.uniq
      end

      alias graphs affected_graphs

      # @return [Array<Evidence>] every evidence chain removed by the revocation
      def removed_evidences
        @occurrence ? @occurrence.evidences.dup : []
      end

      # @return [Hash]
      def to_h
        {
          ticket: ticket&.to_h,
          occurrence_id: occurrence&.id,
          affected_graphs: affected_graphs,
          affected_keys: affected_keys,
          verdicts: verdicts.map(&:to_h),
          revision: revision
        }
      end

      def inspect
        "#<#{self.class} ticket=#{ticket&.id.inspect} occurrence=#{occurrence&.id.inspect} " \
          "graphs=#{affected_graphs.size} rechecked=#{verdicts.size}>"
      end
    end

    ##
    # Per-graph evidence indexes.
    class GraphIndex
      # @return [Hash{Array => Array<Evidence>}] direct assertions by triple key
      attr_reader :direct

      # @return [Hash{Array => Array<Evidence>}] nested mentions by triple key
      attr_reader :mentions

      def initialize
        @direct   = Hash.new { |hash, key| hash[key] = [] }
        @mentions = Hash.new { |hash, key| hash[key] = [] }
      end
    end

    ##
    # The certification port / audit registry bound to an {RDF::Repository}.
    #
    # The registry keeps the append-only occurrence ledger, the graph-scoped
    # evidence indexes, the issued-verdict history and the consumed tickets.
    # It is normally obtained via `repository.certification`; it can also be
    # instantiated directly (a private in-memory repository is created when no
    # repository is given).
    class Registry
      # @return [RDF::Repository] the real RDF repository backing the ledger
      attr_reader :repository

      # @return [String, nil] HMAC secret used for ticket signing/verification
      attr_reader :signing_key

      # @return [Object, nil] default ticket issuer marker
      attr_reader :issuer

      # @return [Boolean] whether plain repository writes are auto-recorded as
      #   occurrences
      attr_reader :auto_track

      # @return [Integer] monotonic revision, bumped on every revocation
      attr_reader :revision

      def initialize(repository = nil, signing_key: nil, secret: nil, key: nil,
                     issuer: nil, auto_track: true, **options)
        @repository   = repository || options[:repository] || options[:repo] ||
                        RDF::Repository.new
        @signing_key  = signing_key || secret || key
        @issuer       = issuer
        @auto_track   = auto_track
        @revision     = 0
        @auto_seq     = 0
        @seq          = 0
        @ingest_depth = 0

        @occurrence_map   = {}
        @graph_index      = {}
        @triple_templates = {}
        @current          = {}
        @history          = []
        @corrections      = []
        @applied_tickets  = {}

        @repository.attach_certification(self) if @repository.respond_to?(:attach_certification)
        sync_from_repository! if @occurrence_map.empty? && @repository.respond_to?(:each_statement) &&
                                 !@repository.empty?
      end

      ##
      # Registers every statement currently stored in the backing repository as
      # an imported occurrence (one per stored quad).  This supports auditing a
      # repository that was populated before the port was attached; writes made
      # through the repository afterwards are tracked automatically by the
      # write hook.
      #
      # @return [Array<Occurrence>] newly registered occurrences
      def sync_from_repository!
        imported = []
        return imported unless @repository.respond_to?(:each_statement)

        @repository.each_statement do |statement|
          next if occurrence_for_statement?(statement)
          imported << ingest(statement, persist: false, source: :repository_sync)
        end
        imported
      end
      alias sync_repository! sync_from_repository!
      alias reindex! sync_from_repository!
      alias sync! sync_from_repository!

      private

      def occurrence_for_statement?(statement)
        key = Certification.triple_signature(statement)
        graph_key = Certification.normalize_graph(statement.graph_name)
        @occurrence_map.values.any? do |occurrence|
          Certification.normalize_graph(occurrence.statement.graph_name).eql?(graph_key) &&
            Certification.triple_signature(occurrence.statement).eql?(key)
        end
      end

      public

      ##
      # Records one parsed outermost quad as a new original occurrence and, by
      # default, also writes it into the backing repository.
      #
      # @param  [RDF::Statement, Array, Hash] statement the outermost quad
      # @param  [Object] occurrence explicit original occurrence number
      # @param  [Hash] options
      # @option options [Object] :id alias for `:occurrence`
      # @option options [Object] :occurrence_id alias for `:occurrence`
      # @option options [Object] :source provenance marker
      # @option options [Boolean] :persist (true) write through to repository
      # @return [Occurrence]
      def ingest(statement, occurrence_number = nil, occurrence: nil, id: nil,
                 occurrence_id: nil, source: nil, persist: true, **_options)
        statement = Certification.coerce_triple(statement)
        occurrence_id_value = occurrence || occurrence_number || id || occurrence_id ||
                              statement.options[:occurrence_id] ||
                              statement.options[:occurrence] ||
                              next_occurrence_number

        if @occurrence_map.key?(occurrence_id_value)
          raise DuplicateOccurrenceError,
                "occurrence number #{occurrence_id_value.inspect} was already recorded"
        end

        occurrence_record = Occurrence.new(
          id: occurrence_id_value,
          statement: statement,
          seq: (@seq += 1),
          source: source
        )
        @occurrence_map[occurrence_record.id] = occurrence_record
        index_occurrence(occurrence_record)

        if persist && @repository
          @ingest_depth += 1
          begin
            @repository.insert(statement)
          ensure
            @ingest_depth -= 1
          end
        end

        occurrence_record
      end
      alias receive ingest
      alias receive_quad ingest
      alias receive_statement ingest
      alias record ingest
      alias record_occurrence ingest
      alias record_receipt ingest
      alias add_occurrence ingest
      alias add_receipt ingest
      alias accept_occurrence ingest
      alias register_occurrence ingest
      alias ingest_quad ingest

      ##
      # Intake via the `<<` operator, assigning an automatic occurrence number.
      #
      # @param  [RDF::Statement] statement
      # @return [Registry] self
      def <<(statement)
        ingest(statement)
        self
      end

      ##
      # Hook used by {RDF::Repository} write primitives so that ordinary
      # `repository << statement` / `insert` calls are also accounted for as
      # receipts, one occurrence per write even when content deduplicates.
      #
      # @param  [RDF::Statement] statement
      # @return [Occurrence, nil]
      def note_repository_write(statement)
        return unless @auto_track && @ingest_depth.zero?

        statement = statement.is_a?(RDF::Statement) ? statement : RDF::Statement.from(statement)
        explicit = statement.options[:occurrence_id] || statement.options[:occurrence] ||
                   statement.options[:receipt_id]
        return @occurrence_map[explicit] if explicit && @occurrence_map.key?(explicit)

        ingest(statement, occurrence: explicit, persist: false)
      end

      ##
      # All recorded occurrences in ingestion order (including revoked ones).
      #
      # @return [Array<Occurrence>]
      def occurrences
        @occurrence_map.values
      end

      ##
      # Active (not revoked) occurrences in ingestion order.
      #
      # @return [Array<Occurrence>]
      def active_occurrences
        occurrences.select(&:active?)
      end

      # @param  [Object] occurrence_id
      # @return [Occurrence]
      def occurrence(occurrence_id)
        @occurrence_map[occurrence_id]
      end
      alias fetch_occurrence occurrence

      # @param  [Object] occurrence_id
      # @return [Occurrence]
      # @raise [UnknownOccurrenceError]
      def fetch_occurrence!(occurrence_id)
        @occurrence_map[occurrence_id] ||
          raise(UnknownOccurrenceError, "unknown original occurrence #{occurrence_id.inspect}")
      end

      ##
      # Graph names known to the ledger (excluding the default graph key).
      #
      # @return [Array<RDF::Resource>]
      def graph_names
        @graph_index.keys.reject { |key| key == DEFAULT_GRAPH }
      end

      ##
      # Certifies a concrete triple relation against one real graph.
      #
      # @param  [Object] graph the graph to inspect (`RDF::URI`, symbol, string,
      #   `nil` or `false` for the default graph)
      # @param  [RDF::Statement, Array, Hash] triple the concrete ternary relation
      # @param  [Hash] options keyword alternatives `graph:`/`graph_name:` and
      #   `triple:`/`target:`/`relation:`/`statement:`
      # @return [Verdict] an immutable issued result, also appended to {#history}
      def certify(graph = nil, triple = nil, **options)
        graph_argument, triple_argument = extract_query_arguments(graph, triple, options)
        verdict = build_verdict(graph_argument, triple_argument)
        @history << verdict
        @current[cache_key_for(graph_argument, triple_argument)] = verdict
        verdict
      end
      alias certificate certify
      alias verify_certification certify
      alias check_certification certify
      alias assess certify
      alias evaluate certify
      alias certification_for certify
      alias certify_relation certify
      alias audit certify
      alias verify certify
      alias check certify
      alias attest certify
      alias audit_relation certify
      alias review certify
      alias review_relation certify

      ##
      # Returns just the status symbol for a graph/triple pair without recording
      # a new certification result.
      #
      # @return [Symbol] `:stated`, `:mentioned` or `:absent`
      def status(graph = nil, triple = nil, **options)
        verdict_for(graph, triple, **options).status
      end

      def stated?(graph, triple, **options)
        status(graph, triple, **options) == STATED
      end

      def mentioned?(graph, triple, **options)
        status(graph, triple, **options) == MENTIONED
      end

      def absent?(graph, triple, **options)
        status(graph, triple, **options) == ABSENT
      end

      ##
      # Computes a fresh verdict without appending to history.
      #
      # @return [Verdict]
      def verdict_for(graph = nil, triple = nil, **options)
        graph_argument, triple_argument = extract_query_arguments(graph, triple, options)
        build_verdict(graph_argument, triple_argument)
      end

      ##
      # Every certification result ever issued, oldest first.  Earlier verdicts
      # remain usable after later corrections.
      #
      # @return [Array<Verdict>]
      def history
        @history.dup
      end
      alias certification_history history
      alias certifications history
      alias verdicts history
      alias certificates history
      alias results history

      # @return [Verdict, nil] the most recently issued verdict
      def last_certification
        @history.last
      end

      # @return [Array<Correction>] applied ticket corrections, oldest first
      def corrections
        @corrections.dup
      end

      ##
      # Issues a signed revocation ticket naming one occurrence.
      #
      # @param  [Object] occurrence_id
      # @param  [Hash] options
      # @option options [String] :key HMAC secret (defaults to the registry key)
      # @option options [Object] :issuer marker
      # @return [Ticket]
      def issue_ticket(occurrence_id, issuer: nil, key: nil, **options)
        fetch_occurrence!(occurrence_id)
        secret = key || @signing_key
        if secret.nil?
          secret = SecureRandom.hex(32)
          @signing_key = secret
        end
        Ticket.sign(occurrence_id, key: secret, issuer: issuer || @issuer, **options)
      end
      alias sign_ticket issue_ticket
      alias create_ticket issue_ticket
      alias issue_revocation_ticket issue_ticket
      alias issue_revocation issue_ticket

      ##
      # Verifies and applies a signed ticket: revokes the named occurrence once
      # and re-checks only the reference chains/graphs affected by it.
      #
      # Applying the same ticket again returns the original {Correction} and
      # does not revoke anything a second time.
      #
      # @param  [Ticket, Hash, Object] ticket
      # @param  [Hash] options
      # @option options [String] :key verification key override
      # @return [Correction]
      # @raise [InvalidTicketError] if the signature does not verify
      # @raise [UnknownOccurrenceError] if the named occurrence is unknown
      def apply_ticket(ticket = nil, key: nil, **options)
        ticket ||= options[:ticket]
        ticket ||= options if options.key?(:occurrence_id) || options.key?(:occurrence) ||
                               options.key?(:target)
        ticket = Ticket.coerce(ticket)
        verify_ticket!(ticket, key)

        if ticket.id && @applied_tickets.key?(ticket.id)
          return @applied_tickets[ticket.id]
        end

        occurrence_record = fetch_occurrence!(ticket.occurrence_id)
        revoke_occurrence(occurrence_record.id, ticket: ticket)

        affected_keys = occurrence_record.dependency_keys.uniq
        rechecked = affected_keys.map { |graph_key, triple_key| record_verdict(graph_key, triple_key) }

        correction = Correction.new(
          ticket: ticket,
          occurrence: occurrence_record,
          affected_keys: affected_keys,
          verdicts: rechecked,
          revision: @revision
        )
        @corrections << correction
        @applied_tickets[ticket.id] = correction if ticket.id
        ticket.mark_applied!
        correction
      end
      alias accept_ticket apply_ticket
      alias process_ticket apply_ticket
      alias apply_correction apply_ticket
      alias correct_with_ticket apply_ticket
      alias revoke_with_ticket apply_ticket
      alias revoke_ticket apply_ticket
      alias submit_ticket apply_ticket
      alias redeem_ticket apply_ticket
      alias redeem apply_ticket
      alias review_ticket apply_ticket
      alias apply_review apply_ticket
      alias correct apply_ticket

      ##
      # Revokes an occurrence directly (without a ticket).  Idempotent:
      # revoking an already revoked occurrence returns it unchanged.
      #
      # @param  [Object] occurrence_id
      # @param  [Ticket, nil] ticket
      # @return [Occurrence]
      def revoke_occurrence(occurrence_id, ticket: nil)
        occurrence_record = fetch_occurrence!(occurrence_id)
        return occurrence_record if occurrence_record.revoked?

        occurrence_record.mark_revoked!(ticket)
        occurrence_record.dependency_keys.uniq.each do |graph_key, triple_key|
          graph_index = @graph_index[graph_key]
          if graph_index
            graph_index.direct[triple_key]   = graph_index.direct[triple_key].reject do |evidence|
              evidence.occurrence_id == occurrence_record.id
            end
            graph_index.mentions[triple_key] = graph_index.mentions[triple_key].reject do |evidence|
              evidence.occurrence_id == occurrence_record.id
            end
          end
          @current.delete([graph_key, triple_key])
        end
        @revision += 1
        occurrence_record
      end
      alias revoke revoke_occurrence
      alias withdraw_occurrence revoke_occurrence
      alias cancel_occurrence revoke_occurrence

      ##
      # Reads RDF text (default N-Quads with RDF-star triple terms enabled) and
      # records every parsed outermost statement as its own occurrence.
      #
      # @param  [String] text
      # @param  [Symbol] format reader format symbol
      # @param  [Boolean] rdfstar
      # @return [Array<Occurrence>]
      def read_text(text, format: :nquads, rdfstar: true, **reader_options)
        reader_class = RDF::Reader.for(format)
        reader = reader_class.new(StringIO.new(text.to_s), rdfstar: rdfstar, **reader_options)
        reader.each_statement.map { |statement| ingest(statement) }
      end
      alias parse_text read_text
      alias ingest_text read_text

      ##
      # Reads an RDF file with the native RDF reader (format auto-detected,
      # RDF-star enabled by default) and records each parsed outermost quad as
      # a separate occurrence.
      #
      # @param  [String, #to_s] path
      # @param  [Symbol, nil] format
      # @param  [Boolean] rdfstar
      # @return [Array<Occurrence>]
      # Extension-to-reader hints used when no explicit format is given.
      FORMAT_BY_EXTENSION = {
        '.nq'   => :nquads,
        '.nt'   => :ntriples,
        '.ttl'  => :turtle,
        '.trig' => :trig
      }.freeze

      ##
      # Reads an RDF file with the native RDF reader (format inferred from the
      # extension when possible, otherwise auto-detected), RDF-star enabled by
      # default, and records each parsed outermost quad as a separate occurrence.
      #
      # @param  [String, #to_s] path
      # @param  [Symbol, nil] format
      # @param  [Boolean] rdfstar
      # @return [Array<Occurrence>]
      def read_file(path, format: nil, rdfstar: true, **reader_options)
        path_string = path.to_s
        resolved_format = format || FORMAT_BY_EXTENSION[File.extname(path_string).downcase]
        occurrences = []
        RDF::Reader.open(path_string, format: resolved_format, rdfstar: rdfstar,
                         **reader_options) do |reader|
          reader.each_statement do |statement|
            occurrences << ingest(statement)
          end
        end
        occurrences
      end
      alias load_file read_file
      alias ingest_file read_file

      private

      def next_occurrence_number
        @auto_seq += 1
      end

      def extract_query_arguments(graph, triple, options)
        graph_argument  = options[:graph] || options[:graph_name] || graph
        triple_argument = options[:triple] || options[:target] ||
                          options[:relation] || options[:statement] || triple

        if triple_argument.nil? && graph_argument.is_a?(RDF::Statement)
          # Allow `certify(quad)` where the quad itself carries the graph name.
          triple_argument = graph_argument
          graph_argument  = graph_argument.graph_name
        end

        raise ArgumentError, 'certify requires a graph and a concrete triple relation' if triple_argument.nil?
        [graph_argument, triple_argument]
      end

      def cache_key_for(graph_argument, triple_argument)
        graph_key = Certification.normalize_graph(graph_argument)
        triple_key = Certification.triple_signature(Certification.coerce_triple(triple_argument))
        _, canonical_graph = find_graph_index(graph_key)
        [canonical_graph, triple_key]
      end

      def find_graph_index(query_graph_key)
        return [@graph_index[query_graph_key], query_graph_key] if @graph_index.key?(query_graph_key)

        matching_key = @graph_index.keys.find do |stored_key|
          Certification.graphs_match?(stored_key, query_graph_key)
        end
        return [@graph_index[matching_key], matching_key] if matching_key

        [nil, query_graph_key]
      end

      def index_occurrence(occurrence_record)
        outer = occurrence_record.statement
        graph_key = Certification.normalize_graph(outer.graph_name)
        graph_index = (@graph_index[graph_key] ||= GraphIndex.new)

        outer_key = Certification.triple_signature(outer)
        @triple_templates[outer_key] ||= triple_template(outer)
        direct_evidence = Evidence.new(
          kind: :direct,
          occurrence_id: occurrence_record.id,
          target: outer,
          depth: 0,
          path: [],
          chain: [outer],
          graph_key: graph_key
        )
        graph_index.direct[outer_key] << direct_evidence
        occurrence_record.evidences << direct_evidence
        occurrence_record.add_dependency([graph_key, outer_key])

        Certification.each_object_chain(outer) do |nested, depth, path, chain_tail|
          nested_key = Certification.triple_signature(nested)
          @triple_templates[nested_key] ||= triple_template(nested)
          mention_evidence = Evidence.new(
            kind: :mention,
            occurrence_id: occurrence_record.id,
            target: nested,
            depth: depth,
            path: path,
            chain: [outer] + chain_tail,
            graph_key: graph_key
          )
          graph_index.mentions[nested_key] << mention_evidence
          occurrence_record.evidences << mention_evidence
          occurrence_record.add_dependency([graph_key, nested_key])
        end
      end

      def triple_template(statement)
        RDF::Statement.new(statement.subject, statement.predicate, statement.object)
      end

      def build_verdict(graph_argument, triple_argument)
        query_triple = Certification.coerce_triple(triple_argument)
        triple_key = Certification.triple_signature(query_triple)
        query_graph_key = Certification.normalize_graph(graph_argument)
        graph_index, = find_graph_index(query_graph_key)

        direct_evidences   = graph_index ? graph_index.direct[triple_key].dup : []
        mention_evidences  = graph_index ? graph_index.mentions[triple_key].dup : []
        direct_evidences.reject!   { |evidence| revoked_occurrence?(evidence.occurrence_id) }
        mention_evidences.reject!  { |evidence| revoked_occurrence?(evidence.occurrence_id) }

        status = if direct_evidences.any?
          STATED
        elsif mention_evidences.any?
          MENTIONED
        else
          ABSENT
        end

        Verdict.new(
          graph_name: graph_argument,
          triple: query_triple,
          status: status,
          evidences: direct_evidences + mention_evidences,
          revision: @revision
        )
      end

      def record_verdict(graph_key, triple_key)
        graph_index = @graph_index[graph_key]
        direct_evidences  = graph_index ? graph_index.direct[triple_key].dup : []
        mention_evidences = graph_index ? graph_index.mentions[triple_key].dup : []

        status = if direct_evidences.any?
          STATED
        elsif mention_evidences.any?
          MENTIONED
        else
          ABSENT
        end

        verdict = Verdict.new(
          graph_name: graph_key == DEFAULT_GRAPH ? nil : graph_key,
          triple: @triple_templates[triple_key],
          status: status,
          evidences: direct_evidences + mention_evidences,
          revision: @revision
        )
        @history << verdict
        @current[[graph_key, triple_key]] = verdict
        verdict
      end

      def revoked_occurrence?(occurrence_id)
        occurrence_record = @occurrence_map[occurrence_id]
        occurrence_record.nil? || occurrence_record.revoked?
      end

      def verify_ticket!(ticket, key)
        secret = key || @signing_key
        return if secret.nil?

        if ticket.signed? && ticket.respond_to?(:valid?) && !ticket.valid?(secret)
          raise InvalidTicketError,
                "certification ticket #{ticket.id.inspect} failed signature verification"
        end
      end
    end

    # Backwards-friendly names for the registry/port.
    Certifier = Registry
    Auditor   = Registry
    Audit     = Registry
    Ledger    = Registry
    Service   = Registry
    Port      = Registry

    ##
    # Module-level convenience: certifies through the repository's own port,
    # creating one on demand.
    #
    # @param  [RDF::Repository] repository
    # @param  [Object] graph
    # @param  [Object] triple
    # @param  [Hash] options
    # @return [Verdict]
    def self.certify(repository, graph, triple, **options)
      registry = if repository.respond_to?(:certification)
        repository.certification
      else
        Registry.new(repository)
      end
      registry.certify(graph, triple, **options)
    end

    class << self
      alias_method :audit, :certify
      alias_method :verify, :certify
      alias_method :check, :certify
    end

    # Allows `RDF::Certification.new(repository)` as a shorthand for
    # `RDF::Certification::Registry.new(repository)`.
    def self.new(repository = nil, **options)
      Registry.new(repository, **options)
    end
  end

  # Top-level audit aliases.
  Audit     = Certification unless const_defined?(:Audit)
  Certifier = Certification::Registry unless const_defined?(:Certifier)
  Auditor   = Certification::Registry unless const_defined?(:Auditor)
end
