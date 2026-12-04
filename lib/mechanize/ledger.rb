# frozen_string_literal: true

require 'cgi'
require 'digest'
require 'json'
require 'securerandom'
require 'uri'

##
# Two-phase prepare/submit support for URL-encoded Mechanize forms.
#
# A device ledger has to send the *same* encoded body to an old registration
# desk and a separate validation desk.  Both desks announce the charsets they
# currently accept (in the registration desk's priority order) and their body
# size limit.  {Mechanize::Ledger::Negotiator} picks the first charset in the
# registration priority that both desks approve and in which every
# actually-successful control (duplicate names kept in document order, the
# clicked submit button included) round-trips verbatim and whose encoded body
# fits both limits.
#
# The chosen body is built once through the regular Mechanize form pipeline
# ({Mechanize::Form#request_data}) and the exact same bytes are sent to the
# validation desk's prepare endpoint and, with the returned prepare ticket, to
# the registration desk's submit endpoint.  A ticket is bound to the protocol
# generation, charset and body digest; when the protocol generation advances
# and the old ticket is no longer accepted the caller must discard it and
# prepare a fresh body instead of reusing the old receipt with different
# encoding.
module Mechanize::Ledger
  PROTOCOL_HEADER_ENCODING = 'X-Ledger-Encoding'
  PROTOCOL_HEADER_TICKET = 'X-Ledger-Ticket'
  PROTOCOL_HEADER_GENERATION = 'X-Ledger-Generation'

  CHARSET_ALIASES = {
    'windows-31j' => 'Windows-31J',
    'cp932'       => 'Windows-31J',
    'ms932'       => 'Windows-31J',
    'ms_kanji'    => 'Windows-31J',
    'cs_windows31j' => 'Windows-31J',
    'shift_jis'   => 'Shift_JIS',
    'shift-jis'   => 'Shift_JIS',
    'sjis'        => 'Shift_JIS',
    'utf-8'       => 'UTF-8',
    'utf8'        => 'UTF-8'
  }.freeze

  module_function

  # Returns the canonical advertised token for a charset name.  Unknown names
  # are returned unchanged (the Ruby Encoding lookup later decides).
  def canonical_charset(name)
    return nil if name.nil?
    CHARSET_ALIASES[name.to_s.downcase] || name.to_s
  end

  # True when two charset declarations denote the same encoding.
  def same_charset?(left, right)
    left_token = canonical_charset(left)
    right_token = canonical_charset(right)
    return true if left_token == right_token

    left_encoding = Encoding.find(left_token) rescue nil
    right_encoding = Encoding.find(right_token) rescue nil
    left_encoding && right_encoding && left_encoding == right_encoding
  end

  def encoding_for(charset)
    Encoding.find(canonical_charset(charset))
  rescue ArgumentError
    nil
  end

  def join_url(base, path)
    base = base.to_s.sub(%r{/\z}, '')
    path = path.to_s.sub(%r{\A/}, '')
    "#{base}/#{path}"
  end

  # Wire codec for application/x-www-form-urlencoded bodies.  The body is a
  # percent-escaped ASCII string; decoding happens at the byte level so that a
  # charset such as Windows-31J is read exactly as the server announced it.
  module WireCodec
    module_function

    # Percent-decode +body+ into the raw charset bytes (ASCII-8BIT).  Literal
    # + characters become spaces as required by the form urlencoded encoding.
    def percent_decode_bytes(body)
      source = body.to_s.b
      decoded = String.new(capacity: source.bytesize).force_encoding(Encoding::ASCII_8BIT)
      index = 0
      while index < source.bytesize
        byte = source.getbyte(index)
        if byte == 0x2B # '+'
          decoded << 0x20
          index += 1
        elsif byte == 0x25 && index + 2 < source.bytesize
          hex = source[index + 1, 2]
          if hex =~ /\A[0-9A-Fa-f]{2}\z/
            decoded << hex.to_i(16)
            index += 3
          else
            decoded << byte
            index += 1
          end
        else
          decoded << byte
          index += 1
        end
      end
      decoded
    end

    # Split raw percent-decoded bytes into ordered +[name_bytes, value_bytes]+
    # pairs, preserving duplicate names and order.
    def split_pairs(raw_bytes)
      raw_bytes.split('&').reject { |part| part.empty? }.map do |part|
        name_bytes, separator, value_bytes = part.partition('=')
        [name_bytes, separator ? value_bytes : String.new.force_encoding(Encoding::ASCII_8BIT)]
      end
    end

    # Read a urlencoded +body+ using +charset+ and return ordered
    # +[name, value]+ pairs as UTF-8 strings.  Raises EncodingError when the
    # bytes are not valid for the announced charset.
    def read_pairs(body, charset)
      encoding = Mechanize::Ledger.encoding_for(charset)
      raise Encoding::ConverterNotFoundError, "unknown charset #{charset.inspect}" unless encoding

      raw_pairs = split_pairs(percent_decode_bytes(body))
      raw_pairs.map do |name_bytes, value_bytes|
        [decode_charset(name_bytes, encoding), decode_charset(value_bytes, encoding)]
      end
    end

    def decode_charset(byte_string, encoding)
      byte_string.dup.force_encoding(encoding).encode(Encoding::UTF_8)
    end

    # Exact wire length (bytes) that Mechanize's query builder produces for
    # the ordered +pairs+ when every name/value is encoded with +charset+.
    def encoded_length(pairs, charset)
      encoding = Mechanize::Ledger.encoding_for(charset)
      pairs.sum do |name, value|
        encoded_name = name.to_s.encode(encoding)
        encoded_value = value.to_s.encode(encoding)
        CGI.escape(encoded_name).bytesize + 1 + CGI.escape(encoded_value).bytesize
      end + ([pairs.size - 1, 0].max * 1) # separators are accounted below
    end

    # Build the percent-escaped body for ordered +pairs+ encoded in +charset+.
    def build_body(pairs, charset)
      encoding = Mechanize::Ledger.encoding_for(charset)
      query = pairs.map do |name, value|
        [CGI.escape(name.to_s.encode(encoding)), CGI.escape(value.to_s.encode(encoding))].join('=')
      end
      query.join('&').b
    end
  end

  class LedgerError < Mechanize::Error; end

  # Raised when no announced encoding lets both desks read every sent control
  # back verbatim within the body limits.  {NegotiationConflict#decision}
  # carries the full candidate trace and a structured blocker list.
  class NegotiationConflict < LedgerError
    attr_reader :decision

    def initialize(decision)
      @decision = decision
      super(decision.diagnosis_text)
    end
  end

  # Raised when a prepare ticket is rejected at submit time (unknown ticket,
  # generation change, charset policy change or body/encoding digest mismatch).
  class TicketRejected < LedgerError
    attr_reader :status, :payload

    def initialize(status, payload)
      @status = status.to_i
      @payload = payload || {}
      super(@payload['error'] || "ledger ticket rejected with status #{@status}")
    end

    def stale_generation?
      @status == 409 && %w[ticket_superseded ticket_stale generation_changed].include?(@payload['error'])
    end
  end

  # Raised when a desk's read-back fields differ from the controls the client
  # actually sent.
  class VerificationMismatch < LedgerError
    attr_reader :expected, :actual

    def initialize(expected, actual)
      @expected = expected
      @actual = actual
      super('validation desk read back different fields than the sent controls')
    end
  end

  # One actually-successful control in document order.
  Control = Struct.new(:name, :value, :source, :order, keyword_init: true) do
    def pair
      [name, value]
    end

    def description
      label = "#{name.inspect}=#{value.inspect}"
      source == 'submit_button' ? "submit button #{label}" : "control #{label}"
    end
  end

  # Capabilities currently announced by one desk.  +charsets+ is ordered by
  # the desk's preference; for the registration desk that order drives the
  # negotiation priority.
  class Capabilities
    attr_reader :desk, :generation, :charsets, :max_body_bytes

    def initialize(desk:, generation:, charsets:, max_body_bytes:)
      @desk = desk.to_s
      @generation = generation.to_i
      @charsets = Array(charsets).map { |charset| Mechanize::Ledger.canonical_charset(charset) }
      @max_body_bytes = max_body_bytes.to_i
    end

    def allows?(charset)
      @charsets.any? { |announced| Mechanize::Ledger.same_charset?(announced, charset) }
    end

    def to_h
      {
        'desk' => @desk,
        'generation' => @generation,
        'charsets' => @charsets,
        'max_body_bytes' => @max_body_bytes
      }
    end

    def self.from_hash(hash)
      new(
        desk: hash['desk'] || hash[:desk],
        generation: hash['generation'] || hash[:generation] || 0,
        charsets: hash['charsets'] || hash[:charsets] || [],
        max_body_bytes: hash['max_body_bytes'] || hash[:max_body_bytes] || 0
      )
    end
  end

  # The prepare ticket (准备票) returned by the validation desk.  It binds a
  # protocol generation, an encoding and the SHA-256 of the exact body bytes.
  class Ticket
    attr_accessor :id, :generation, :encoding, :body_sha256, :fields, :status, :item_id

    def initialize(id:, generation:, encoding:, body_sha256:, fields: [], status: 'issued', item_id: nil)
      @id = id
      @generation = generation.to_i
      @encoding = Mechanize::Ledger.canonical_charset(encoding)
      @body_sha256 = body_sha256
      @fields = fields
      @status = status
      @item_id = item_id
    end

    def to_h
      {
        'id' => @id,
        'generation' => @generation,
        'encoding' => @encoding,
        'body_sha256' => @body_sha256,
        'fields' => @fields,
        'status' => @status,
        'item_id' => @item_id
      }
    end

    def self.from_hash(hash)
      new(
        id: hash['id'] || hash[:id],
        generation: hash['generation'] || hash[:generation],
        encoding: hash['encoding'] || hash[:encoding],
        body_sha256: hash['body_sha256'] || hash[:body_sha256],
        fields: hash['fields'] || hash[:fields] || [],
        status: hash['status'] || hash[:status] || 'issued',
        item_id: hash['item_id'] || hash[:item_id]
      )
    end
  end

  # Trace for one candidate charset.
  CandidateReport = Struct.new(:token, :registration_allows, :validation_allows,
                               :encodable, :wire_bytes, :limit_bytes, :blockers,
                               keyword_init: true) do
    def acceptable?
      registration_allows && validation_allows && encodable && limit_bytes.nil?
    end
  end

  # Result of {Negotiator.choose}.  When no charset works +chosen_token+ is
  # nil and +blockers+ explains exactly which control, approved encoding or
  # body limit prevents the two desks from reading the same body.
  class Decision
    attr_reader :chosen_token, :candidates, :controls, :registration, :validation

    def initialize(controls:, registration:, validation:, candidates:, chosen_token:)
      @controls = controls
      @registration = registration
      @validation = validation
      @candidates = candidates
      @chosen_token = chosen_token
    end

    def success?
      !@chosen_token.nil?
    end

    def chosen_encoding
      Mechanize::Ledger.encoding_for(@chosen_token) if success?
    end

    # Structured list of blocker descriptions across all rejected candidates.
    def blockers
      @candidates.flat_map { |candidate| candidate.blockers }
    end

    def blocking_controls
      blockers.select { |blocker| blocker[:kind] == :control }
    end

    def diagnosis
      return [] if success?

      lines = []
      @candidates.each do |candidate|
        candidate.blockers.each do |blocker|
          lines << blocker.merge(charset: candidate.token)
        end
      end
      lines
    end

    def diagnosis_text
      return "ledger encoding negotiated: #{@chosen_token}" if success?

      parts = diagnosis.map do |blocker|
        case blocker[:kind]
        when :control
          "charset #{blocker[:charset]} cannot round-trip #{blocker[:control]} " \
            "(offending character #{blocker[:character].inspect}, U+#{blocker[:codepoint]})"
        when :approval
          "charset #{blocker[:charset]} is not announced by #{blocker[:desk]}"
        when :limit
          "encoded body is #{blocker[:actual]} bytes but #{blocker[:desk]} limit is #{blocker[:limit]} bytes"
        else
          blocker[:message].to_s
        end
      end
      "no common encoding: #{parts.join('; ')}"
    end

    def to_h
      {
        'chosen' => @chosen_token,
        'registration' => @registration.to_h,
        'validation' => @validation.to_h,
        'candidates' => @candidates.map { |candidate|
          {
            'charset' => candidate.token,
            'registration_allows' => candidate.registration_allows,
            'validation_allows' => candidate.validation_allows,
            'encodable' => candidate.encodable,
            'wire_bytes' => candidate.wire_bytes,
            'limit_bytes' => candidate.limit_bytes,
            'blockers' => candidate.blockers
          }
        },
        'blockers' => diagnosis
      }
    end
  end

  # Selects the common encoding using the registration desk's priority order.
  module Negotiator
    module_function

    def choose(controls, registration, validation)
      candidates = []
      chosen = nil

      registration.charsets.each do |token|
        candidate = evaluate(token, controls, registration, validation)
        candidates << candidate
        if candidate.acceptable? && chosen.nil?
          chosen = token
        end
      end

      Decision.new(
        controls: controls,
        registration: registration,
        validation: validation,
        candidates: candidates,
        chosen_token: chosen
      )
    end

    def evaluate(token, controls, registration, validation)
      registration_allows = registration.allows?(token)
      validation_allows = validation.allows?(token)
      blockers = []

      unless registration_allows
        blockers << { kind: :approval, desk: registration.desk, charset: token,
                      message: "registration desk #{registration.desk} does not announce #{token}" }
      end
      unless validation_allows
        blockers << { kind: :approval, desk: validation.desk, charset: token,
                      message: "validation desk #{validation.desk} does not announce #{token}" }
      end

      encoding = Mechanize::Ledger.encoding_for(token)
      encodable = true
      if encoding.nil?
        encodable = false
        blockers << { kind: :approval, desk: nil, charset: token,
                      message: "Ruby has no encoding named #{token.inspect}" }
      else
        controls.each do |control|
          [['name', control.name], ['value', control.value]].each do |part, text|
            next if text.nil? || text.ascii_only?
            begin
              text.encode(encoding)
            rescue EncodingError
              offending = text.each_char.find { |char| !encodable_character?(char, encoding) } || text
              codepoint = offending.respond_to?(:ord) ? offending.ord : nil
              encodable = false
              blockers << {
                kind: :control,
                charset: token,
                part: part,
                control: control.description,
                control_name: control.name,
                control_value: control.value,
                source: control.source,
                character: offending,
                codepoint: codepoint ? format('%04X', codepoint) : nil,
                message: "#{control.description} #{part} is not representable in #{token}"
              }
            end
          end
        end
      end

      pairs = controls.map(&:pair)
      wire_bytes =
        if encodable && encoding
          WireCodec.encoded_length(pairs, token)
        else
          nil
        end

      limit_block = nil
      if wire_bytes
        [registration, validation].each do |desk|
          if desk.max_body_bytes.positive? && wire_bytes > desk.max_body_bytes
            limit_block = {
              kind: :limit, charset: token, desk: desk.desk,
              actual: wire_bytes, limit: desk.max_body_bytes,
              message: "body #{wire_bytes} bytes exceeds #{desk.desk} limit #{desk.max_body_bytes}"
            }
            blockers << limit_block
          end
        end
      end

      CandidateReport.new(
        token: token,
        registration_allows: registration_allows,
        validation_allows: validation_allows,
        encodable: encodable,
        wire_bytes: wire_bytes,
        limit_bytes: limit_block ? limit_block[:limit] : nil,
        blockers: blockers
      )
    end

    # Strict encodability probe used to identify the first offending character.
    def encodable_character?(char, encoding)
      char.encode(encoding)
      true
    rescue EncodingError
      false
    end
  end

  # The negotiated, byte-stable submission bundle: one canonical control list,
  # one chosen charset and one body that is sent verbatim to both desks.
  class PreparedBody
    attr_reader :form, :button, :controls, :encoding, :body,
                :registration_caps, :validation_caps, :decision
    attr_accessor :ticket, :prepare_payload

    def initialize(form:, button:, controls:, encoding:, body:,
                   registration_caps:, validation_caps:, decision:)
      @form = form
      @button = button
      @controls = controls
      @encoding = Mechanize::Ledger.canonical_charset(encoding)
      @body = body.to_s.b
      @registration_caps = registration_caps
      @validation_caps = validation_caps
      @decision = decision
      @ticket = nil
      @prepare_payload = nil
    end

    def pairs
      @controls.map(&:pair)
    end

    def body_sha256
      Digest::SHA256.hexdigest(@body)
    end

    def invalidate_ticket!
      @ticket = nil
      @prepare_payload = nil
    end
  end

  # Result of a {Client#deliver} orchestration.
  DeliveryResult = Struct.new(:prepared, :submit_payload, :retried, :superseded_error,
                              keyword_init: true) do
    def ticket
      prepared.ticket
    end
  end

  # Drives the prepare/submit protocol over a normal Mechanize agent.  The
  # agent may talk to real local WEBrick doubles or to the socket-free
  # {Mechanize::Ledger::InProcessNetwork} transport used by the bundled
  # scenario and tests.
  class Client
    attr_reader :agent

    def initialize(agent = nil)
      @agent = agent || Mechanize.new
    end

    # Fetch and parse the capabilities document announced by +base_url+.
    def capabilities(base_url)
      page = @agent.get(Mechanize::Ledger.join_url(base_url, 'ledger/capabilities'))
      Capabilities.from_hash(JSON.parse(page.body))
    end

    # Build the single shared body for +form+ clicked with +button+.  Fetches
    # current capabilities unless they are supplied, negotiates the common
    # encoding and renders the body through Mechanize's own form pipeline.
    def build_prepared(form, button = nil, registration: nil, validation: nil,
                       registration_capabilities: nil, validation_capabilities: nil)
      registration_caps = registration_capabilities || capabilities(registration)
      validation_caps = validation_capabilities || capabilities(validation)

      controls = collect_controls(form, button)
      decision = Negotiator.choose(controls, registration_caps, validation_caps)
      raise NegotiationConflict.new(decision) unless decision.success?

      form.reset
      form.add_button_to_query(button) if button
      form.encoding = decision.chosen_token
      body = form.request_data

      PreparedBody.new(
        form: form,
        button: button,
        controls: controls,
        encoding: decision.chosen_token,
        body: body,
        registration_caps: registration_caps,
        validation_caps: validation_caps,
        decision: decision
      )
    end

    # Send the shared body to the validation desk's prepare endpoint and
    # verify the read-back fields match the sent controls exactly.  Returns
    # the issued {Ticket}.
    def prepare(prepared, validation_base: nil, prepare_url: nil)
      url = prepare_url || Mechanize::Ledger.join_url(validation_base, 'ledger/prepare')
      headers = protocol_headers(prepared, generation: prepared.validation_caps.generation)
      result = post_entity(url, prepared.body, headers)

      payload = parse_json(result)
      if result.status < 200 || result.status >= 300 || !payload['ticket']
        raise TicketRejected.new(result.status, payload)
      end

      ticket = Ticket.from_hash(payload['ticket'])
      read_back = payload['fields'] || []
      unless read_back == prepared.pairs
        raise VerificationMismatch.new(prepared.pairs, read_back)
      end

      prepared.ticket = ticket
      prepared.prepare_payload = payload
      ticket
    end

    # Send the exact same body to the registration desk with the prepare
    # ticket.  Honors the clicked button's own +formaction+ when no explicit
    # +submit_url+ is given.  Returns the registration response payload.
    def submit(prepared, registration_base: nil, submit_url: nil)
      url = submit_url || resolve_submit_url(prepared, registration_base)
      headers = protocol_headers(prepared,
                                 ticket: prepared.ticket&.id,
                                 generation: prepared.registration_caps.generation)
      result = post_entity(url, prepared.body, headers)
      payload = parse_json(result)

      if result.status < 200 || result.status >= 300
        raise TicketRejected.new(result.status, payload)
      end

      payload
    end

    # Full prepare -> submit delivery.  If the registration desk supersedes the
    # ticket because the protocol generation changed, the old ticket is
    # discarded, current capabilities are re-read and a fresh body is prepared
    # and submitted exactly once.  The old receipt is never reused with a
    # different encoding.
    def deliver(form, button = nil, registration_base:, validation_base:)
      prepared = build_prepared(
        form, button,
        registration: registration_base,
        validation: validation_base
      )
      prepare(prepared, validation_base: validation_base)

      begin
        payload = submit(prepared, registration_base: registration_base)
        DeliveryResult.new(prepared: prepared, submit_payload: payload, retried: false)
      rescue TicketRejected => error
        raise unless error.stale_generation?

        prepared.invalidate_ticket!
        fresh_registration = capabilities(registration_base)
        fresh_validation = capabilities(validation_base)
        rebuilt = build_prepared(
          form, button,
          registration_capabilities: fresh_registration,
          validation_capabilities: fresh_validation
        )
        prepare(rebuilt, validation_base: validation_base)
        payload = submit(rebuilt, registration_base: registration_base)
        DeliveryResult.new(prepared: rebuilt, submit_payload: payload,
                           retried: true, superseded_error: error)
      end
    end

    private

    def collect_controls(form, button)
      form.reset
      form.add_button_to_query(button) if button

      order = 0
      form.successful_controls.map do |control|
        source = control.is_a?(Mechanize::Form::Submit) ||
                 control.is_a?(Mechanize::Form::Button) && clicked_button?(control, button) ?
                   'submit_button' : 'field'
        control.query_value.map do |name, value|
          Mechanize::Ledger::Control.new(
            name: name.to_s,
            value: value.to_s,
            source: source,
            order: order += 1
          )
        end
      end.flatten
    end

    def clicked_button?(control, button)
      button && control.equal?(button)
    end

    def protocol_headers(prepared, ticket: nil, generation: nil)
      headers = {
        'Content-Type' => "application/x-www-form-urlencoded; charset=#{prepared.encoding}",
        'Content-Length' => prepared.body.bytesize.to_s,
        PROTOCOL_HEADER_ENCODING => prepared.encoding,
        PROTOCOL_HEADER_GENERATION => generation.to_s
      }
      headers[PROTOCOL_HEADER_TICKET] = ticket if ticket
      headers
    end

    def resolve_submit_url(prepared, registration_base)
      button = prepared.button
      formaction = button&.node&.[]('formaction')
      if formaction && !formaction.empty?
        base_uri = prepared.form.page&.uri || URI(registration_base)
        return URI.parse(base_uri.to_s).merge(formaction).to_s
      end
      Mechanize::Ledger.join_url(registration_base, 'ledger/submit')
    end

    def post_entity(url, body, headers)
      page = @agent.request_with_entity(:post, url, body, headers)
      HttpResult.new(page.code.to_i, page.body, page.response)
    rescue Mechanize::ResponseCodeError => error
      body = error.page&.body
      HttpResult.new(error.response_code.to_i, body, error.page&.response)
    end

    def parse_json(result)
      return {} if result.body.nil? || result.body.empty?
      JSON.parse(result.body)
    rescue JSON::ParserError
      { 'raw' => result.body }
    end
  end

  # Minimal HTTP result captured from a Mechanize page or a ResponseCodeError.
  HttpResult = Struct.new(:status, :body, :response) do
    def ok?
      status >= 200 && status < 300
    end
  end
end

# Convenience entry points on every URL-encoded form.  The ordinary
# Mechanize::Form#submit path is untouched and still works exactly as before.
class Mechanize::Form
  # Build the negotiated shared body and run the validation desk prepare phase.
  # Returns the {Mechanize::Ledger::PreparedBody} with its ticket attached.
  def ledger_prepare(validation_base, button = nil, registration_base = nil, client: nil)
    ledger_client(client).then do |ledger_client|
      prepared = ledger_client.build_prepared(
        self, button,
        registration: registration_base,
        validation: validation_base
      )
      ledger_client.prepare(prepared, validation_base: validation_base)
      prepared
    end
  end

  # Submit a prepared body to the registration desk with its ticket.
  def ledger_submit(prepared, registration_base, submit_url: nil, client: nil)
    ledger_client(client).submit(prepared, registration_base: registration_base,
                                         submit_url: submit_url)
  end

  # One-shot prepare plus submit with stale-ticket regeneration.
  def ledger_deliver(registration_base, validation_base, button = nil, client: nil)
    ledger_client(client).deliver(
      self, button,
      registration_base: registration_base,
      validation_base: validation_base
    )
  end

  private

  def ledger_client(client)
    client || Mechanize::Ledger::Client.new(@mech || Mechanize.new)
  end
end
