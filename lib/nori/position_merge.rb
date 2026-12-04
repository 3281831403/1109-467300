require "digest"
require "set"

require "nori/position_qname"

class Nori

  # Position merge (仓位合单) receiving flow for Nori.
  #
  # Supplier position tickets arrive out of order: the merge decides
  # precedence by the supplier's original supplement order number (原补单号),
  # not by receipt order. Each ticket is parsed through Nori's standards
  # profile with namespace identity (actual URI + local name), so only the
  # standard XML Schema Instance `xsi:nil="true"` vocabulary is a real
  # cancellation and groups/fields in different namespaces stay distinct
  # even when their prefix-stripped local names coincide.
  #
  # A whole-group clear suppresses every child change ordered before it; a
  # later child ticket only sets its own field. A review voucher revokes one
  # specified group clear, and old values return only when no other active
  # clear and no later real child change still covers them. Ingestion is
  # idempotent on the supplier ticket identity, sealing freezes the period
  # and lists the clears that remain revocable, and the merged table is
  # reduced from retained normalized events rather than by re-reading old
  # XML bodies.
  #
  # @example
  #   ledger = Nori::PositionMerge.new
  #   ledger.receive(baseline_xml)   # shelf=S1, bin=B6, order 0
  #   ledger.receive(clear20_xml)    # order 20, whole group xsi:nil
  #   ledger.receive(shelf30_xml)    # order 30, shelf=S2
  #   ledger.receive(bin10_xml)      # order 10, bin=B7, arrives late
  #   ledger.value("zone", "bin")    # => nil (clear 20 covers order 10)
  #   ledger.revoke_clear("20", voucher_no: "RV-1")
  #   ledger.value("zone", "bin")    # => "B7"
  #   ledger.value("zone", "shelf")  # => "S2"
  class PositionMerge

    class << self
      def normalize_name(name)
        name.to_s.downcase.gsub(/[\s_\-.:]/, "")
      end

      # Builds a ledger and receives one or more original tickets in turn,
      # returning the ledger so callers can query the merged table or apply
      # vouchers and seals.
      def merge(*xml_documents, parser: :nokogiri, **options)
        ledger = new(:parser => parser, **options)
        xml_documents.each { |xml| ledger.receive(xml) }
        ledger
      end
    end

    XSI_NAMESPACE = Nori::NamespaceSupport::XSI_NAMESPACE_URI

    DEFAULT_GROUP_LOCAL_NAMES = %w[
      zone position positions location locations group groups area bay dock
      warehouse warehousezone positiongroup locationgroup binzone storagezone
      仓位 库位 位置 区域 库区 货位
    ].freeze

    GROUP_DISCRIMINATOR_LOCALS = %w[
      id code ref key zonecode positioncode locationcode groupcode
      groupid zoneid positionid locationid binid
    ].freeze

    ORDER_NAME_EXACT = %w[
      supplementno supplementnumber supplementorderno supplementid supplementcode
      supplementserial supplementsequence
      originalsupplementno originalsupplementnumber originalorderno originalticketno
      originalbono originalbudanno originalbudanhao
      orderno ordernumber orderid ordercode orderseq
      ticketno ticketnumber ticketid ticketcode
      budanno budanhao buno buhao budanorderno
      sequenceno sequencenumber seqno seqnumber serialno serialnumber
      docno documentno documentnumber dispatchno shipmentno patchno
      补单号 原补单号 补充单号 补单编号 单号 订单号 单据号
    ].map { |name| normalize_name(name) }.freeze

    ORDER_NAME_REGEX = /\A(?:supplement|supplemental|original|order|ticket|bu|budan|patch|sequence|seq|serial|doc|document|dispatch|shipment)[a-z0-9]*(?:no|number|num|id|code|seq|sequence)?\z/.freeze

    ORDER_FALLBACK_NAMES = %w[
      no number num id seq sequence index day date sort sortorder orderindex lineno
    ].freeze

    ORDER_FALLBACK_REGEX = /\A(?:no|number|num|id|seq|sequence|index|day|date|sort)\d*\z/.freeze

    VOUCHER_NO_EXACT = %w[
      voucherno vouchernumber voucherid voucherref voucher
      reviewvoucherno reviewvouchernumber reviewvoucher reviewvoucherid
      auditvoucherno auditvoucher auditvouchernumber
      certificateno certificate certificateid
      pingzhenghao fuhuipingzhenghao pingzhengbianhao
      凭证号 凭证编号 复核凭证号
    ].map { |name| normalize_name(name) }.freeze

    TARGET_NAME_EXACT = %w[
      targetsupplementno targetorderno targetticketno targetbudanno
      targetclearno targetclearid targetclearnumber targetclear
      targetno targetid targetref target
      clearno clearid clearnumber clearref
      revokeclear revokeclearno cancelclear cancelclearno
      withdrawclear reverseclear clearvoucher
      目标补单号 指定补单号 目标单号 撤销清空 取消清空 指定清空
    ].map { |name| normalize_name(name) }.freeze

    SEAL_ACCOUNT_EXACT = %w[
      sealaccount sealaccountno sealaccountnumber sealaccountid
      sealnumber sealno sealid sealcode sealref seal
      closeaccount closingaccount sealedaccount accountseal
      fengzhanghao fengzhang 封账号 封帐号 封账号码 封帐号
    ].map { |name| normalize_name(name) }.freeze

    SEAL_THROUGH_EXACT = %w[
      throughno throughorderno throughsupplementno
      uptosupplementno uptoorderno lastsupplementno latestsupplementno
      lastorderno cutoffno cutofforderno cutoff supplementthrough sealedthrough
    ].map { |name| normalize_name(name) }.freeze

    ACTION_NAME_EXACT = %w[action type kind operation op actiontype].map { |name| normalize_name(name) }.freeze

    REVOKE_ACTION_REGEX = /(?:revoke|cancel|undo|withdraw|reverse|recall|撤[销回]?|取消|作废|复核)/i.freeze

    # A normalized ticket extracted from one XML document, independent of the
    # parser backend that produced the tree.
    Extraction = Struct.new(
      :order_raw, :voucher_no, :target_raw, :seal_account, :seal_through,
      :action_text, :kind, :operations, :warnings, :fingerprint,
      keyword_init: true
    )

    # A retained original ticket with its receiving status.
    class Ticket
      attr_reader :arrival_seq, :ticket_id, :identity, :order_raw, :kind,
                  :raw_xml, :normalized, :parser_checks, :errors,
                  :receipt_no, :reason, :warnings

      def initialize(attributes)
        @arrival_seq = attributes[:arrival_seq]
        @ticket_id = attributes[:ticket_id]
        @identity = attributes[:identity]
        @order_raw = attributes[:order_raw]
        @kind = attributes[:kind]
        @raw_xml = attributes[:raw_xml]
        @normalized = attributes[:normalized] || {}
        @parser_checks = attributes[:parser_checks] || {}
        @errors = attributes[:errors] || {}
        @status = attributes[:status] || :accepted
        @reason = attributes[:reason]
        @receipt_no = attributes[:receipt_no]
        @warnings = attributes[:warnings] || []
        @body_retained = !@raw_xml.nil?
      end

      attr_accessor :status, :receipt_no, :reason

      def applied?
        status == :accepted
      end

      def duplicate?
        status == :duplicate
      end

      def rejected?
        status == :rejected
      end

      def body_retained?
        @body_retained
      end

      def drop_body!
        @raw_xml = nil
        @body_retained = false
      end

      def to_h
        hash = {
          "ticket_id" => ticket_id, "identity" => identity, "arrival_seq" => arrival_seq,
          "order_raw" => order_raw, "kind" => kind, "status" => status.to_s,
          "receipt_no" => receipt_no,
          "warnings" => warnings, "parser_checks" => parser_checks, "errors" => errors,
          "body_retained" => body_retained?, "normalized" => normalized
        }
        hash["reason"] = reason.to_s if reason
        hash
      end
    end

    # The acknowledgement returned for every receiving call. Repeating the
    # same original ticket returns the original receipt with +duplicate+ set.
    Receipt = Struct.new(
      :receipt_no, :ticket_id, :status, :reason, :order, :kind,
      :duplicate, :warnings, :summary, keyword_init: true
    ) do
      def ok?
        status == :accepted || status == :duplicate
      end
    end

    # A group-clear event as visible to callers.
    ClearView = Struct.new(
      :clear_id, :number, :order_raw, :order_sort, :group_id,
      :group_uri, :group_local, :discriminator, :ticket_id,
      :revoked, :voucher_no, keyword_init: true
    ) do
      def active?
        !revoked
      end
    end

    RevocationResult = Struct.new(
      :ok, :status, :clear_id, :number, :voucher_no, :duplicate,
      :pending, :changes, :message, keyword_init: true
    ) do
      def applied?
        ok && !duplicate
      end
    end

    SealRecord = Struct.new(
      :account, :through_raw, :through_sort, :arrival_seq, :ticket_id,
      :cancellable_numbers, keyword_init: true
    )

    def initialize(options = {})
      @parser = (options[:parser] || :nokogiri).to_sym
      @other_parser = @parser == :nokogiri ? :rexml : :nokogiri
      @group_local_names = (options[:group_names] || DEFAULT_GROUP_LOCAL_NAMES).map { |name| name.to_s.downcase }

      @tickets = []
      @tickets_by_identity = {}
      @events = []
      @group_registry = {}
      @revocations = {}
      @seals = []
      @pending_revocations = []
      @acknowledgements = {}
      @arrival_seq = 0
      @event_seq = 0
      @receipt_seq = 0
      @seal = nil
    end

    attr_reader :parser, :tickets, :events, :seals, :options

    # The latest seal record (封账), or nil before sealing.
    def current_seal
      @seal
    end
    alias seal_record current_seal

    # The current seal account number (封账号), or nil before sealing.
    def seal_number
      @seal&.account
    end

    # Receives one original position ticket as XML. The document is parsed
    # through both Nori parser entries for cross-checking; ordering and
    # merge effects follow the supplier order number.
    #
    # @param xml [String] the original ticket XML
    # @param metadata [Hash] optional overrides (`:order`, `:ticket_id`,
    #   `:voucher_no`, `:target`, `:seal_account`, `:through`); keyword
    #   options are accepted as well
    # @return [Receipt] the acknowledgement (repeat deliveries are idempotent)
    def receive(xml, metadata = nil, **keyword_metadata)
      metadata = (metadata || {}).merge(keyword_metadata)
      xml_text = xml.respond_to?(:to_str) ? xml.to_str : xml.to_s
      @arrival_seq += 1
      arrival = @arrival_seq

      primary_extraction, primary_error = read_safe(xml_text, @parser)
      cross_extraction, cross_error = read_safe(xml_text, @other_parser)

      checks = build_parser_checks(primary_extraction, cross_extraction, primary_error, cross_error)

      extraction = primary_extraction || cross_extraction
      if extraction.nil?
        return reject_ticket(xml_text, arrival, metadata, :parse_error,
                             { @parser => primary_error, @other_parser => cross_error }, checks)
      end

      apply_metadata_overrides!(extraction, metadata)

      identity = ticket_identity(extraction, metadata)
      if existing = @tickets_by_identity[identity]
        return repeat_receipt(existing, arrival, checks)
      end

      ticket = Ticket.new(
        :arrival_seq => arrival,
        :ticket_id => metadata[:ticket_id] || "TKT-#{arrival.to_s.rjust(6, "0")}",
        :identity => identity,
        :order_raw => extraction.order_raw,
        :kind => extraction.kind,
        :raw_xml => xml_text,
        :normalized => extraction.to_h,
        :parser_checks => checks,
        :warnings => extraction.warnings
      )

      if extraction.kind == :seal
        accept_seal_ticket(ticket, extraction, metadata)
      elsif extraction.kind == :voucher || metadata[:target] || extraction.target_raw
        accept_voucher_ticket(ticket, extraction, metadata)
      else
        accept_position_ticket(ticket, extraction, metadata)
      end
    end
    alias ingest receive
    alias accept receive
    alias add_ticket receive
    alias submit receive
    alias process_ticket receive
    alias merge_ticket receive
    alias handle receive
    alias process receive

    # Records a repeated delivery acknowledgement for a receipt/ticket.
    # Receipts are repeatable: this never touches merge state or other tickets.
    def acknowledge(receipt_no, ticket_id: nil)
      key = receipt_no.to_s
      repeated = @acknowledgements.key?(key)
      @acknowledgements[key] = (@acknowledgements[key] || 0) + 1
      { "receipt_no" => key, "ticket_id" => ticket_id, "deliveries" => @acknowledgements[key], "repeated" => repeated }
    end
    alias record_receipt acknowledge

    # Acknowledgement delivery counts keyed by receipt number.
    def receipts
      @acknowledgements.dup
    end

    # Seeds an initial position state (the sample's shelf=S1/bin=B6 baseline)
    # as normalized field events at supplier order +0+.
    def seed(group, fields, uri: nil, order: "0", ticket_id: nil)
      qname = PositionQName.parse(group.is_a?(PositionQName) ? group : [uri, group])
      group_ref = register_group(qname, nil)
      ticket_id ||= "SEED-#{group_ref["id"]}"
      fields.each do |field, value|
        field_qname = PositionQName.parse(field.is_a?(PositionQName) ? field : [uri, field])
        append_field_event(group_ref, field_qname, value, order, ticket_id, deleted: value.nil?)
      end
      @tickets << seed_ticket_record(ticket_id, order, group_ref, fields)
      self
    end

    # Current effective merged positions: `{ group_id => { field_id => value } }`.
    # Fields with no effective value are present with +nil+; use {#value}
    # for scalar lookup.
    def positions
      compute_table
    end
    alias state positions
    alias table positions
    alias merged_positions positions
    alias result positions
    alias view positions
    alias current_positions positions
    alias merged_table positions

    # Prefix-stripped legacy dashboard view: local group name maps to
    # namespace URI maps to local field name maps to effective value. The old
    # prefix-stripped board can therefore resolve a bare `zone` key to the
    # real namespace-qualified group(s) behind it.
    def dashboard
      table = compute_table
      result = Hash.new { |hash, key| hash[key] = {} }
      @group_registry.each_value do |group|
        fields = table[group["id"]] || {}
        field_view = {}
        fields.each do |field_id, value|
          qname = PositionQName.parse(field_id)
          field_view[qname.bare] = value
        end
        result[group["group_local"]][group["group_uri"] || ""] = field_view
      end
      result
    end
    alias board dashboard
    alias legacy_dashboard dashboard

    # All known groups as plain identity hashes.
    def groups
      @group_registry.values.map { |group| group.dup }
    end

    # Every group whose local name matches, across namespace URIs. This is how
    # the prefix-stripped dashboard finds the genuinely affected groups when
    # several URIs share a local name.
    def groups_by_local_name(local_name)
      wanted = local_name.to_s.downcase
      @group_registry.values.select { |group| group["group_local"].downcase == wanted }.map(&:dup)
    end
    alias find_groups_by_local_name groups_by_local_name

    # Resolves a group reference (a registry hash from {#groups} or
    # {#find_group}, a {ClearView}, a QName, canonical id, qualified name
    # with scope, or a bare local name) to its registry hash.
    def find_group(reference, uri: nil)
      return reference.dup if reference.is_a?(Hash) && reference.key?("id")
      if reference.is_a?(ClearView)
        return @group_registry[reference.group_id]&.dup ||
               { "id" => reference.group_id, "group_uri" => reference.group_uri,
                 "group_local" => reference.group_local, "disc" => reference.discriminator }
      end
      return @group_registry[reference] && @group_registry[reference].dup if reference.is_a?(String) && @group_registry.key?(reference)

      qname =
        if reference.is_a?(PositionQName)
          reference
        elsif reference.is_a?(Array)
          PositionQName.new(reference[0], reference[1])
        else
          PositionQName.parse(reference.to_s)
        end

      if qname.namespace_uri || qname.to_s.include?("{")
        match = @group_registry.values.find { |group| group["group_uri"] == qname.namespace_uri && group["group_local"] == qname.local_name }
        return match&.dup
      end

      candidates = groups_by_local_name(qname.local_name)
      candidates = candidates.select { |group| group["group_uri"] == uri } if uri
      return candidates.first&.dup if candidates.size == 1
      return candidates.first&.dup if candidates.empty? && uri.nil? && @group_registry.size == 1

      nil
    end
    alias group find_group

    # Effective value of one child field, resolved through namespace + local
    # identity. Returns nil when the field is absent, deleted or covered.
    def value(group_reference, field_reference, uri_value = nil, uri: nil, field_uri: nil)
      uri = uri || uri_value
      group = find_group(group_reference, :uri => uri)
      return nil unless group

      field_qname =
        if field_reference.is_a?(PositionQName)
          field_reference
        elsif field_reference.is_a?(Array)
          PositionQName.new(field_uri || field_reference[0], field_reference[1])
        else
          parsed = PositionQName.parse(field_reference.to_s)
          field_uri ? PositionQName.new(field_uri, parsed.local_name) : parsed
        end

      table = compute_table
      fields = table[group["id"]] || {}
      if fields.key?(field_qname.to_s)
        return fields[field_qname.to_s]
      end

      match = fields.keys.find do |field_id|
        qname = PositionQName.parse(field_id)
        qname.local_name.downcase == field_qname.local_name.downcase &&
          (field_uri.nil? || qname.namespace_uri == field_uri)
      end
      match ? fields[match] : nil
    end
    alias field_value value
    alias get value

    # All group-clear events, with their current revoked state.
    def clears
      @events.select { |event| event["kind"] == "group_clear" }.map do |event|
        revocation = @revocations[event["clear_id"]]
        ClearView.new(
          :clear_id => event["clear_id"],
          :number => event["clear_number"],
          :order_raw => event["order_raw"],
          :order_sort => event["order_sort"],
          :group_id => event["group_id"],
          :group_uri => event["group_uri"],
          :group_local => event["group_local"],
          :discriminator => event["disc"],
          :ticket_id => event["ticket_id"],
          :revoked => revocation ? true : false,
          :voucher_no => revocation && revocation["voucher_no"]
        )
      end
    end
    alias clearings clears
    alias group_clears clears

    # Clears not cancelled by a review voucher.
    def active_clears
      clears.reject(&:revoked)
    end

    # The old clearings that may still be cancelled in future: exactly the
    # currently active group clears. The seal record snapshots this list at
    # seal time; this method always reflects the live ledger.
    def cancellable_clears
      active_clears
    end
    alias revocable_clears cancellable_clears
    alias cancellable_clearings cancellable_clears

    # Cancels (revokes) exactly one specified group clear via a review
    # voucher. The target is the clear ticket's original supplement number
    # (e.g. `"20"`), its stable clear id, or a {ClearView}. Repeating the
    # same voucher is idempotent; revoking an already revoked clear reports
    # the existing revocation without changing other tickets.
    def revoke_clear(target, voucher_id = nil, voucher_no: nil, voucher: nil)
      voucher_number = voucher_no || voucher || voucher_id || "RV-#{@event_seq + 1}"
      clear = resolve_clear(target)

      if clear.nil?
        @pending_revocations << { "target" => target.to_s, "voucher_no" => voucher_number, "at_arrival" => @arrival_seq }
        return RevocationResult.new(
          :ok => true, :status => :pending, :clear_id => target.to_s,
          :number => nil, :voucher_no => voucher_number,
          :duplicate => false, :pending => true, :changes => [],
          :message => "clear #{target.inspect} not received yet; revocation queued"
        )
      end

      if existing = @revocations[clear.clear_id]
        if existing["voucher_no"] == voucher_number
          return RevocationResult.new(
            :ok => true, :status => :duplicate, :clear_id => clear.clear_id,
            :number => clear.number, :voucher_no => voucher_number,
            :duplicate => true, :pending => false, :changes => [],
            :message => "voucher #{voucher_number} already revoked #{clear.number}"
          )
        end
        return RevocationResult.new(
          :ok => true, :status => :already_revoked, :clear_id => clear.clear_id,
          :number => clear.number, :voucher_no => existing["voucher_no"],
          :duplicate => false, :pending => false, :changes => [],
          :message => "clear #{clear.number} already revoked by #{existing["voucher_no"]}"
        )
      end

      before = compute_table
      revocation = {
        "clear_id" => clear.clear_id,
        "number" => clear.number,
        "voucher_no" => voucher_number,
        "ticket_id" => clear.ticket_id,
        "arrival_seq" => @arrival_seq
      }
      @revocations[clear.clear_id] = revocation
      append_event("clear_revoked", {
        "clear_id" => clear.clear_id,
        "clear_number" => clear.number,
        "voucher_no" => voucher_number
      }, :order_raw => clear.order_raw)
      after = compute_table
      changes = diff_tables(before, after)

      RevocationResult.new(
        :ok => true, :status => :revoked, :clear_id => clear.clear_id,
        :number => clear.number, :voucher_no => voucher_number,
        :duplicate => false, :pending => false, :changes => changes,
        :message => "revoked group clear #{clear.number} via voucher #{voucher_number}"
      )
    end
    alias cancel_clear revoke_clear
    alias reverse_clear revoke_clear
    alias revoke revoke_clear
    alias cancel revoke_clear

    # Issues the supplier seal account number (封账号). The seal certifies
    # that every earlier supplement ticket is complete; the returned record
    # carries the old clearings still allowed to be cancelled. After sealing,
    # late tickets for orders at or before the cutoff are rejected as
    # closed-period; the merged table keeps reducing from stored events and
    # never needs a re-read of old XML.
    def seal(account, through_value = nil, through: nil, metadata: {})
      account_value = account.to_s
      if existing = @seals.find { |record| record.account == account_value }
        return existing
      end

      through_raw = through || through_value || metadata[:through]
      through_order = through_raw.nil? ? nil : PositionOrder.new(through_raw)
      cancellable = cancellable_clears.map(&:number)

      record = SealRecord.new(
        :account => account_value,
        :through_raw => through_raw.nil? ? nil : through_raw.to_s,
        :through_sort => through_order&.sort_key,
        :arrival_seq => @arrival_seq,
        :ticket_id => metadata[:ticket_id] || "SEAL-#{account_value}",
        :cancellable_numbers => cancellable
      )
      @seals << record
      @seal = record
      append_event("seal", {
        "account" => account_value,
        "through_raw" => record.through_raw,
        "through_sort" => record.through_sort,
        "cancellable_numbers" => cancellable
      }, :order_raw => record.through_raw || "seal")
      record
    end
    alias seal_account seal
    alias seal_books seal
    alias close_books seal

    def sealed?
      !@seal.nil?
    end

    # Original tickets in arrival order, including accepted, duplicate and
    # rejected records.
    def tickets
      @tickets.dup
    end
    alias originals tickets
    alias sources tickets
    alias received_tickets tickets

    def applied_tickets
      @tickets.select(&:applied?)
    end
    alias changed_tickets applied_tickets
    alias accepted_tickets applied_tickets

    def rejected_tickets
      @tickets.select(&:rejected?)
    end

    def duplicate_tickets
      @tickets.select(&:duplicate?)
    end

    # Re-parses every retained original body through both Nori parser entries
    # and compares the normalized extraction fingerprints. Accepted changes
    # and rejected originals are both covered.
    def verify_originals
      @tickets.map do |ticket|
        unless ticket.body_retained? && ticket.raw_xml
          next { "ticket_id" => ticket.ticket_id, "identity" => ticket.identity,
                 "status" => ticket.status.to_s, "body_retained" => false,
                 "consistent" => nil, "parsers" => {} }
        end

        nokogiri_extraction, nokogiri_error = read_safe(ticket.raw_xml, :nokogiri)
        rexml_extraction, rexml_error = read_safe(ticket.raw_xml, :rexml)
        nokogiri_fp = nokogiri_extraction&.fingerprint
        rexml_fp = rexml_extraction&.fingerprint
        {
          "ticket_id" => ticket.ticket_id,
          "identity" => ticket.identity,
          "status" => ticket.status.to_s,
          "body_retained" => true,
          "consistent" => nokogiri_fp && rexml_fp && nokogiri_fp == rexml_fp,
          "parsers" => {
            "nokogiri" => { "ok" => !nokogiri_error, "fingerprint" => nokogiri_fp, "error" => nokogiri_error },
            "rexml" => { "ok" => !rexml_error, "fingerprint" => rexml_fp, "error" => rexml_error }
          }
        }
      end
    end
    alias verify_sources verify_originals
    alias cross_check_originals verify_originals

    # Cross-checks one XML document through both Nori parsing entries.
    def cross_check(xml)
      primary, primary_error = read_safe(xml, @parser)
      other, other_error = read_safe(xml, @other_parser)
      primary_fp = primary&.fingerprint
      other_fp = other&.fingerprint
      {
        "nokogiri" => (@parser == :nokogiri ? primary_fp : other_fp),
        "rexml" => (@parser == :rexml ? primary_fp : other_fp),
        "consistent" => primary_fp && other_fp && primary_fp == other_fp,
        "errors" => { @parser => primary_error, @other_parser => other_error }.compact
      }
    end

    # Re-parses one retained original ticket through the chosen Nori parsing
    # entry and returns the plain Nori hash, so a caller can independently
    #核对 the changed or rejected original from either entry (`:nokogiri` or
    # `:rexml`). Returns nil when the body was pruned or the ticket is unknown.
    def original_hash(ticket_id, parser: :nokogiri, standards: true)
      ticket = @tickets.find { |candidate| candidate.ticket_id == ticket_id || candidate.identity == ticket_id }
      return nil unless ticket && ticket.body_retained? && ticket.raw_xml

      Nori.new(:standards => standards, :parser => parser.to_sym).parse(ticket.raw_xml)
    end
    alias reparse_original original_hash

    # Drops retained raw XML bodies that are no longer needed for state
    # reduction. Normalized operations remain in the event log and every
    # value needed to restore a revoked clear is retained there, so the table
    # stays correct without re-reading old XML.
    def prune_bodies!
      pruned = []
      @tickets.each do |ticket|
        next unless ticket.body_retained? && ticket.raw_xml
        ticket.drop_body!
        pruned << ticket.ticket_id
      end
      pruned
    end
    alias compact_sources! prune_bodies!
    alias gc_bodies! prune_bodies!
    alias prune_sources! prune_bodies!

    # Feeds a review voucher XML ticket into the receiving flow; the voucher
    # names the one group clear to cancel.
    def review_voucher(xml, metadata = {})
      receive(xml, metadata)
    end
    alias submit_voucher review_voucher

    # Additional conventional names for the seal/closure action.
    alias freeze_books seal
    alias lock_books seal
    alias close_period seal

    # Additional names for source auditing against both Nori entries.
    alias check_originals verify_originals
    alias audit_sources verify_originals
    alias verify_sources! verify_originals

    # Additional names for the prefix-stripped legacy board view.
    alias prefix_stripped_dashboard dashboard
    alias stripped_board dashboard
    alias to_board dashboard

    # Resolves every group affected by a prefix-stripped local-name lookup.
    alias resolve_affected_groups groups_by_local_name
    alias affected_groups_by_local_name groups_by_local_name

    # Plain-data snapshot of the ledger (events, tickets, revocations, seals)
    # suitable for persistence; restoring never reparses XML.
    def to_h
      {
        "version" => 1,
        "parser" => @parser.to_s,
        "group_names" => @group_local_names,
        "arrival_seq" => @arrival_seq,
        "event_seq" => @event_seq,
        "receipt_seq" => @receipt_seq,
        "events" => @events,
        "group_registry" => @group_registry,
        "revocations" => @revocations.values,
        "seals" => @seals.map(&:to_h),
        "pending_revocations" => @pending_revocations,
        "acknowledgements" => @acknowledgements,
        "tickets" => @tickets.map(&:to_h)
      }
    end
    alias snapshot to_h

    def self.from_h(data)
      ledger = new(parser: data["parser"]&.to_sym || :nokogiri,
                   group_names: data["group_names"])
      ledger.instance_variable_set(:@arrival_seq, data["arrival_seq"] || 0)
      ledger.instance_variable_set(:@event_seq, data["event_seq"] || 0)
      ledger.instance_variable_set(:@receipt_seq, data["receipt_seq"] || 0)
      ledger.instance_variable_set(:@events, data["events"] || [])
      ledger.instance_variable_set(:@group_registry, data["group_registry"] || {})
      ledger.instance_variable_set(:@revocations, (data["revocations"] || []).each_with_object({}) { |rev, hash| hash[rev["clear_id"]] = rev })
      seals = (data["seals"] || []).map do |hash|
        SealRecord.new(hash.transform_keys(&:to_sym))
      end
      ledger.instance_variable_set(:@seals, seals)
      ledger.instance_variable_set(:@seal, seals.last)
      ledger.instance_variable_set(:@pending_revocations, data["pending_revocations"] || [])
      ledger.instance_variable_set(:@acknowledgements, data["acknowledgements"] || {})
      (data["tickets"] || []).each do |hash|
        ticket = Ticket.new(
          :arrival_seq => hash["arrival_seq"], :ticket_id => hash["ticket_id"],
          :identity => hash["identity"], :order_raw => hash["order_raw"],
          :kind => hash["kind"]&.to_sym, :raw_xml => nil,
          :normalized => hash["normalized"] || {}, :parser_checks => {},
          :errors => {}, :status => hash["status"]&.to_sym || :accepted,
          :reason => hash["reason"]&.to_sym, :receipt_no => hash["receipt_no"],
          :warnings => hash["warnings"] || []
        )
        ledger.instance_variable_get(:@tickets) << ticket
        ledger.instance_variable_get(:@tickets_by_identity)[ticket.identity] = ticket
      end
      ledger
    end

    def self.restore(data)
      from_h(data)
    end

    private

    def read_safe(xml, parser)
      extraction = Reader.read(xml, parser, @group_local_names)
      [extraction, nil]
    rescue StandardError => error
      [nil, "#{error.class}: #{error.message}"]
    end

    def build_parser_checks(primary, cross, primary_error, cross_error)
      {
        @parser => { "ok" => !primary_error, "fingerprint" => primary&.fingerprint, "error" => primary_error },
        @other_parser => { "ok" => !cross_error, "fingerprint" => cross&.fingerprint, "error" => cross_error },
        "consistent" => !primary_error && !cross_error &&
                        primary&.fingerprint && cross&.fingerprint &&
                        primary.fingerprint == cross.fingerprint
      }
    end

    def apply_metadata_overrides!(extraction, metadata)
      extraction.order_raw = metadata[:order] || metadata[:order_no] || metadata[:number] || extraction.order_raw
      extraction.voucher_no = metadata[:voucher_no] || metadata[:voucher] || extraction.voucher_no
      extraction.target_raw = metadata[:target] || metadata[:target_clear] || extraction.target_raw
      extraction.seal_account = metadata[:seal_account] || extraction.seal_account
      extraction.seal_through = metadata[:through] || extraction.seal_through
    end

    def ticket_identity(extraction, metadata)
      return metadata[:ticket_id].to_s if metadata[:ticket_id]
      return "voucher:#{extraction.voucher_no}" if extraction.kind == :voucher && extraction.voucher_no
      return "seal:#{extraction.seal_account}" if extraction.kind == :seal && extraction.seal_account
      return "order:#{PositionOrder.new(extraction.order_raw).raw}" if extraction.order_raw && !extraction.order_raw.to_s.empty?
      "fingerprint:#{Digest::SHA256.hexdigest(extraction.fingerprint || "")}"
    end

    def repeat_receipt(existing, arrival, checks)
      Receipt.new(
        :receipt_no => existing.receipt_no || receipt_number,
        :ticket_id => existing.ticket_id, :status => :duplicate,
        :reason => :duplicate, :order => existing.order_raw, :kind => existing.kind,
        :duplicate => true, :warnings => existing.warnings,
        :summary => { "arrival_seq" => arrival, "parser_checks_consistent" => checks["consistent"] }
      )
    end

    def reject_ticket(xml_text, arrival, metadata, reason, errors, checks)
      @receipt_seq += 1
      receipt_no = "RCPT-#{@receipt_seq.to_s.rjust(6, "0")}"
      ticket_id = metadata[:ticket_id] || "TKT-#{arrival.to_s.rjust(6, "0")}"
      ticket = Ticket.new(
        :arrival_seq => arrival, :ticket_id => ticket_id,
        :identity => metadata[:ticket_id] || "rejected:#{Digest::SHA256.hexdigest(xml_text)[0, 16]}",
        :order_raw => metadata[:order], :kind => :unknown,
        :raw_xml => xml_text, :normalized => {}, :parser_checks => checks,
        :errors => errors, :status => :rejected, :reason => reason
      )
      ticket.receipt_no = receipt_no
      @tickets << ticket
      @tickets_by_identity[ticket.identity] = ticket
      Receipt.new(
        :receipt_no => receipt_no, :ticket_id => ticket_id, :status => :rejected,
        :reason => reason, :order => metadata[:order], :kind => :unknown,
        :duplicate => false, :warnings => [], :summary => { "errors" => errors }
      )
    end

    def accept_seal_ticket(ticket, extraction, metadata)
      record = seal(extraction.seal_account, through: extraction.seal_through,
                     metadata: { :ticket_id => ticket.ticket_id })
      ticket.status = :accepted
      ticket.receipt_no = receipt_number
      @tickets << ticket
      @tickets_by_identity[ticket.identity] = ticket
      Receipt.new(
        :receipt_no => ticket.receipt_no, :ticket_id => ticket.ticket_id, :status => :accepted,
        :order => extraction.order_raw, :kind => :seal, :duplicate => false,
        :warnings => extraction.warnings,
        :summary => { "seal_account" => record.account, "cancellable_clears" => record.cancellable_numbers }
      )
    end

    def accept_voucher_ticket(ticket, extraction, metadata)
      target = extraction.target_raw || metadata[:target]
      voucher_number = extraction.voucher_no || metadata[:voucher_no] ||
                       "RV-#{ticket.arrival_seq.to_s.rjust(6, "0")}"
      result = revoke_clear(target, voucher_no: voucher_number) if target
      ticket.status = :accepted
      ticket.receipt_no = receipt_number
      @tickets << ticket
      @tickets_by_identity[ticket.identity] = ticket
      Receipt.new(
        :receipt_no => ticket.receipt_no, :ticket_id => ticket.ticket_id, :status => :accepted,
        :order => extraction.order_raw, :kind => :voucher, :duplicate => false,
        :warnings => extraction.warnings + (result&.pending ? ["revocation_pending"] : []),
        :summary => { "target" => target, "revocation" => result&.to_h }
      )
    end

    def accept_position_ticket(ticket, extraction, metadata)
      order = extraction.order_raw
      if order.nil? || order.to_s.empty?
        ticket.status = :rejected
        ticket.reason = :missing_order
        ticket.receipt_no = receipt_number
        @tickets << ticket
        @tickets_by_identity[ticket.identity] = ticket
        return Receipt.new(
          :receipt_no => ticket.receipt_no, :ticket_id => ticket.ticket_id,
          :status => :rejected, :reason => :missing_order, :kind => extraction.kind,
          :warnings => extraction.warnings, :summary => {}
        )
      end

      if closed_period?(order) && metadata[:force] != true
        ticket.status = :rejected
        ticket.reason = :closed_period
        ticket.receipt_no = receipt_number
        @tickets << ticket
        @tickets_by_identity[ticket.identity] = ticket
        return Receipt.new(
          :receipt_no => ticket.receipt_no, :ticket_id => ticket.ticket_id,
          :status => :rejected, :reason => :closed_period, :order => order,
          :kind => extraction.kind, :warnings => extraction.warnings,
          :summary => { "seal_account" => @seal.account, "cutoff" => @seal.through_raw }
        )
      end

      ticket.receipt_no = receipt_number
      @tickets << ticket
      @tickets_by_identity[ticket.identity] = ticket

      extraction.operations.each do |operation|
        apply_operation(operation, order, ticket)
      end
      apply_pending_revocations!

      Receipt.new(
        :receipt_no => ticket.receipt_no, :ticket_id => ticket.ticket_id, :status => :accepted,
        :reason => nil, :order => order, :kind => extraction.kind, :duplicate => false,
        :warnings => extraction.warnings,
        :summary => { "operations" => extraction.operations.size,
                      "groups" => extraction.operations.map { |op| op["group_local"] }.uniq }
      )
    end

    def apply_operation(operation, order_raw, ticket)
      order = PositionOrder.new(order_raw)
      group_ref = register_group(PositionQName.new(operation["group_uri"], operation["group_local"]),
                                 operation["disc"])
      case operation["kind"]
      when "group_clear"
        clear_id = "clear:#{order_raw}:#{group_ref["id"]}"
        append_event("group_clear", {
          "clear_id" => clear_id,
          "clear_number" => order_raw.to_s,
          "group_id" => group_ref["id"],
          "group_uri" => group_ref["group_uri"],
          "group_local" => group_ref["group_local"],
          "disc" => group_ref["disc"]
        }, :order_raw => order_raw, :order_sort => order.sort_key, :ticket_id => ticket.ticket_id,
           :arrival_seq => ticket.arrival_seq)
      when "field_set"
        field_qname = PositionQName.new(operation["field_uri"], operation["field_local"])
        append_field_event(group_ref, field_qname, operation["value"], order_raw, ticket.ticket_id,
                           :deleted => operation["deleted"], :arrival_seq => ticket.arrival_seq,
                           :order_sort => order.sort_key)
      end
    end

    def append_field_event(group_ref, field_qname, value, order_raw, ticket_id, deleted: false,
                           arrival_seq: @arrival_seq, order_sort: nil)
      order_sort ||= PositionOrder.new(order_raw).sort_key
      append_event("field_set", {
        "group_id" => group_ref["id"],
        "group_uri" => group_ref["group_uri"],
        "group_local" => group_ref["group_local"],
        "disc" => group_ref["disc"],
        "field_id" => field_qname.to_s,
        "field_uri" => field_qname.namespace_uri,
        "field_local" => field_qname.local_name,
        "value" => deleted ? nil : value,
        "deleted" => deleted
      }, :order_raw => order_raw.to_s, :order_sort => order_sort, :ticket_id => ticket_id,
         :arrival_seq => arrival_seq)
    end

    def append_event(kind, data, order_raw: nil, order_sort: nil, ticket_id: nil, arrival_seq: nil)
      @event_seq += 1
      @events << {
        "seq" => @event_seq,
        "kind" => kind,
        "arrival_seq" => arrival_seq || @arrival_seq,
        "order_raw" => order_raw,
        "order_sort" => order_sort || (order_raw ? PositionOrder.new(order_raw).sort_key : nil),
        "ticket_id" => ticket_id
      }.merge(data)
    end

    def register_group(qname, discriminator)
      disc = discriminator.to_s.empty? ? nil : discriminator.to_s
      group_id = "#{qname}#{disc ? "##{disc}" : ""}"
      @group_registry[group_id] ||= {
        "id" => group_id,
        "group_uri" => qname.namespace_uri,
        "group_local" => qname.local_name,
        "disc" => disc
      }
      @group_registry[group_id]
    end

    def seed_ticket_record(ticket_id, order, group_ref, fields)
      Ticket.new(
        :arrival_seq => @arrival_seq, :ticket_id => ticket_id,
        :identity => "seed:#{ticket_id}", :order_raw => order.to_s, :kind => :update,
        :raw_xml => nil,
        :normalized => { "seed" => true, "group" => group_ref["id"], "fields" => fields.keys },
        :status => :accepted, :receipt_no => receipt_number
      )
    end

    def receipt_number
      @receipt_seq += 1
      "RCPT-#{@receipt_seq.to_s.rjust(6, "0")}"
    end

    def closed_period?(order_raw)
      return false unless @seal && @seal.through_raw
      PositionOrder.new(order_raw) <= PositionOrder.new(@seal.through_raw)
    end

    def resolve_clear(target)
      return target if target.is_a?(ClearView)
      target_text = target.to_s
      clears.find { |clear| clear.clear_id == target_text || clear.number == target_text || clear.ticket_id == target_text }
    end

    def apply_pending_revocations!
      return if @pending_revocations.empty?

      remaining = []
      @pending_revocations.each do |pending|
        clear = resolve_clear(pending["target"])
        if clear
          revoke_clear(clear, voucher_no: pending["voucher_no"])
        else
          remaining << pending
        end
      end
      @pending_revocations = remaining
    end

    def compute_table
      revoked_ids = @revocations.keys.to_set
      active_clears = @events.select do |event|
        event["kind"] == "group_clear" && !revoked_ids.include?(event["clear_id"])
      end
      clears_by_group = active_clears.group_by { |event| event["group_id"] }

      table = {}
      @group_registry.each_key { |group_id| table[group_id] = {} }

      field_events = @events.select { |event| event["kind"] == "field_set" }
      field_events.group_by { |event| [event["group_id"], event["field_id"]] }.each do |(group_id, field_id), sets|
        ordered = sets.sort_by { |event| [event["order_sort"] || [], event["arrival_seq"]] }
        covering = clears_by_group[group_id] || []
        chosen = ordered.reverse.find { |set_event| !suppressed_by_any?(set_event, covering) }
        table[group_id] ||= {}
        table[group_id][field_id] = chosen ? chosen["value"] : nil
      end
      table
    end

    def suppressed_by_any?(field_event, clear_events)
      clear_events.any? do |clear_event|
        compare_order(clear_event["order_sort"], field_event["order_sort"]) > 0
      end
    end

    def compare_order(left_sort, right_sort)
      return 0 if left_sort.nil? && right_sort.nil?
      return -1 if left_sort.nil?
      return 1 if right_sort.nil?

      left_sort <=> right_sort
    end

    def diff_tables(before, after)
      changes = []
      (before.keys | after.keys).each do |group_id|
        before_fields = before[group_id] || {}
        after_fields = after[group_id] || {}
        (before_fields.keys | after_fields.keys).each do |field_id|
          old_value = before_fields[field_id]
          new_value = after_fields[field_id]
          next if old_value == new_value

          qname = PositionQName.parse(field_id)
          changes << {
            "group_id" => group_id,
            "group_local" => @group_registry[group_id]&.[]("group_local"),
            "group_uri" => @group_registry[group_id]&.[]("group_uri"),
            "field" => field_id,
            "field_local" => qname.local_name,
            "from" => old_value,
            "to" => new_value
          }
        end
      end
      changes
    end

    # Namespace-aware ticket reader over a Nori parse tree.
    class Reader

      META_CATEGORIES = %i[order voucher target seal through action].freeze

      def self.read(xml, parser, group_local_names)
        nori = Nori.new(:standards => true, :parser => parser,
                        :advanced_typecasting => false)
        root = nori.parse_tree(xml)
        raise "empty XML document" if root.nil?

        reader = new(root, group_local_names)
        reader.read
      end

      def initialize(root, group_local_names)
        @root = root
        @group_local_names = group_local_names.map(&:downcase)
        @candidates = []
        collect_candidates(root)
      end

      def read
        order_raw = pick(:order)
        voucher_no = pick(:voucher)
        target_raw = pick(:target)
        seal_account = pick(:seal)
        seal_through = pick(:through)
        action_text = pick(:action)

        warnings = []
        nil_spellings = collect_nil_spellings
        warnings.concat(nil_spellings)

        operations = []
        group_nodes.each do |group_node|
          operations.concat(extract_group(group_node, warnings))
        end

        kind = infer_kind(seal_account, target_raw, action_text, operations)
        extraction = Extraction.new(
          :order_raw => order_raw,
          :voucher_no => voucher_no,
          :target_raw => target_raw,
          :seal_account => seal_account,
          :seal_through => seal_through,
          :action_text => action_text,
          :kind => kind,
          :operations => operations,
          :warnings => warnings
        )
        extraction.fingerprint = fingerprint(extraction)
        extraction
      end

      private

      def collect_candidates(node)
        if leaf_element?(node)
          add_candidate(:element, node.local_name, node_text(node))
        end
        node.attributes.each do |attr_key, attr_value|
          add_candidate(:attribute, NamespaceSupport.local_name_of(attr_key), attr_value)
        end
        node.children.each do |child|
          collect_candidates(child) if child.is_a?(XMLUtilityNode)
        end
      end

      def add_candidate(source, raw_name, value)
        normalized = PositionMerge.normalize_name(raw_name)
        return if normalized.empty?
        @candidates << { :source => source, :name => raw_name.to_s, :norm => normalized,
                         :value => value.to_s.strip }
      end

      def leaf_element?(node)
        !node.children.any? { |child| child.is_a?(XMLUtilityNode) }
      end

      def node_text(node)
        node.children.select { |child| child.is_a?(String) }.join.strip
      end

      def pick(category)
        matches = @candidates.select { |candidate| candidate_matches?(category, candidate) }
        return nil if matches.empty?

        ranked = matches.map { |candidate| [score(category, candidate), candidate] }
        ranked.sort_by { |score, _| -score }.first.last[:value]
      end

      def candidate_matches?(category, candidate)
        return false if candidate[:value].empty?

        norm = candidate[:norm]
        return matches_category?(category, norm) unless category == :order

        return true if ORDER_NAME_EXACT.include?(norm) || ORDER_NAME_REGEX.match?(norm)
        return true if (ORDER_FALLBACK_NAMES.include?(norm) || ORDER_FALLBACK_REGEX.match?(norm)) &&
                       candidate[:value] =~ /\d/

        false
      end

      def matches_category?(category, norm)
        case category
        when :order then ORDER_NAME_EXACT.include?(norm) || ORDER_NAME_REGEX.match?(norm)
        when :voucher then VOUCHER_NO_EXACT.include?(norm) || (norm.include?("voucher") && norm =~ /(no|number|id)$/)
        when :target then TARGET_NAME_EXACT.include?(norm) || target_like?(norm)
        when :seal then SEAL_ACCOUNT_EXACT.include?(norm) || (norm.include?("seal") && norm =~ /(account|no|number|id|code)$/)
        when :through then SEAL_THROUGH_EXACT.include?(norm)
        when :action then ACTION_NAME_EXACT.include?(norm)
        end
      end

      def target_like?(norm)
        return true if norm.include?("target") && norm =~ /(no|number|id|clear|supplement|order|ticket)/
        return true if norm =~ /^(revoke|cancel|withdraw|reverse)(clear|supplement|order|ticket)?(no|number|id)?$/
        return true if norm =~ /^clear(no|number|id)$/
        false
      end

      def score(category, candidate)
        norm = candidate[:norm]
        score = candidate[:source] == :element ? 10 : 0
        exact_list = case category
                     when :order then ORDER_NAME_EXACT
                     when :voucher then VOUCHER_NO_EXACT
                     when :target then TARGET_NAME_EXACT
                     when :seal then SEAL_ACCOUNT_EXACT
                     when :through then SEAL_THROUGH_EXACT
                     when :action then ACTION_NAME_EXACT
                     end
        index = exact_list.index(norm)
        score += 1000 - index if index
        score += 50 if ORDER_NAME_REGEX.match?(norm) && category == :order
        score
      end

      def group_nodes
        nodes = []
        walk(@root) { |node| nodes << node if group_node?(node) }
        nodes.uniq
      end

      def walk(node, &block)
        yield node
        node.children.each { |child| walk(child, &block) if child.is_a?(XMLUtilityNode) }
      end

      def group_node?(node)
        local = node.local_name.to_s.downcase
        return true if @group_local_names.include?(local)
        return true if node.nil_element?
        return true if node.children.any? { |child| child.is_a?(XMLUtilityNode) && data_leaf?(child) }
        false
      end

      def data_leaf?(node)
        return false if meta_local?(node.local_name)
        return false if @group_local_names.include?(node.local_name.to_s.downcase)

        leaf_element?(node) && (node_text(node) != "" || node.nil_element?)
      end

      def meta_local?(local_name)
        norm = PositionMerge.normalize_name(local_name)
        META_CATEGORIES.any? { |category| matches_category?(category, norm) }
      end

      def standard_nil?(node)
        node.nil_element?
      end

      def collect_nil_spellings
        warnings = []
        walk(@root) do |node|
          node.attributes.each_key do |key|
            next unless key.to_s =~ /^(([^:]+):)?nil$/
            recognized = Nori::NamespaceSupport.standard_nil_attribute?(key, node.namespace_scope, true)
            unless recognized
              warnings << "non_standard_nil_ignored:#{key}"
            end
          end
        end
        warnings.uniq
      end

      def extract_group(group_node, warnings)
        qname = PositionQName.from_node(group_node)
        discriminator = discriminator_value(group_node)

        if standard_nil?(group_node)
          return [operation_hash("group_clear", qname, discriminator)]
        end

        operations = []
        field_nodes(group_node).each do |field_node|
          field_qname = PositionQName.from_node(field_node)
          if standard_nil?(field_node)
            operations << operation_hash("field_set", qname, discriminator,
                                         :field => field_qname, :value => nil, :deleted => true)
          else
            operations << operation_hash("field_set", qname, discriminator,
                                         :field => field_qname, :value => node_text(field_node),
                                         :deleted => false)
          end
        end
        operations
      end

      def field_nodes(group_node)
        nodes = []
        group_node.children.each do |child|
          next unless child.is_a?(XMLUtilityNode)
          if leaf_element?(child)
            nodes << child
          else
            walk(child) { |descendant| nodes << descendant if leaf_element?(descendant) && !meta_local?(descendant.local_name) }
          end
        end
        nodes.reject { |node| meta_local?(node.local_name) }
      end

      def discriminator_value(node)
        node.attributes.each do |key, value|
          local = NamespaceSupport.local_name_of(key).downcase
          next unless GROUP_DISCRIMINATOR_LOCALS.include?(local)

          return value.to_s
        end
        nil
      end

      def operation_hash(kind, group_qname, discriminator, field: nil, value: nil, deleted: false)
        hash = {
          "kind" => kind,
          "group_uri" => group_qname.namespace_uri,
          "group_local" => group_qname.local_name,
          "disc" => discriminator
        }
        if kind == "field_set"
          hash["field_uri"] = field.namespace_uri
          hash["field_local"] = field.local_name
          hash["value"] = value
          hash["deleted"] = deleted
        end
        hash
      end

      def infer_kind(seal_account, target_raw, action_text, operations)
        return :seal if seal_account
        return :voucher if target_raw || action_text =~ REVOKE_ACTION_REGEX
        return :clear if operations.any? { |op| op["kind"] == "group_clear" }
        return :update if operations.any? { |op| op["kind"] == "field_set" }
        :unknown
      end

      def fingerprint(extraction)
        payload = [
          extraction.order_raw, extraction.voucher_no, extraction.target_raw,
          extraction.seal_account, extraction.seal_through, extraction.action_text,
          extraction.kind, extraction.operations.map { |op| op.sort.to_h }
        ]
        Digest::SHA256.hexdigest(payload.inspect)
      end
    end
  end

  PositionLedger = PositionMerge unless defined?(PositionLedger)
  PositionMerger = PositionMerge unless defined?(PositionMerger)
  PositionConsolidator = PositionMerge unless defined?(PositionConsolidator)
  PositionMergeLedger = PositionMerge unless defined?(PositionMergeLedger)
  PositionReconciler = PositionMerge unless defined?(PositionReconciler)
  PositionReceiving = PositionMerge unless defined?(PositionReceiving)
end
