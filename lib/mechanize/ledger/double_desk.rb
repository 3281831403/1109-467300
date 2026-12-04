# frozen_string_literal: true

require 'digest'
require 'json'
require 'time'

require 'mechanize/ledger'

module Mechanize::Ledger
  # A request as seen by a local double desk.  The in-process transport and
  # the optional WEBrick adapter both build these.
  DoubleRequest = Struct.new(:method, :path, :headers, :body, keyword_init: true) do
    def header(name)
      wanted = name.to_s.downcase
      headers.each do |key, value|
        return value if key.to_s.downcase == wanted
      end
      nil
    end
  end

  # A response returned by a double desk; the transport turns it into a real
  # Net::HTTPResponse (in-process) or a WEBrick response (real server).
  DoubleResponse = Struct.new(:status, :headers, :body, keyword_init: true) do
    def initialize(status: 200, headers: {}, body: String.new)
      super
      self.headers = headers.transform_keys(&:to_s)
      self.body = body.to_s
    end

    def json_payload
      JSON.parse(body)
    rescue JSON::ParserError
      nil
    end
  end

  # One recorded reception at a double desk: exact bytes, read-back fields and
  # the protocol generation active when the request arrived.
  DeskRecord = Struct.new(:seq, :desk, :method, :target, :host, :raw_body,
                           :content_type, :declared_charset, :generation,
                           :ticket_id, :status, :fields, :error, :received_at,
                           keyword_init: true) do
    def raw_hex
      raw_body.bytes.map { |byte| format('%02X', byte) }.join(' ')
    end

    def to_h
      {
        seq: seq,
        desk: desk,
        method: method,
        target: target,
        host: host,
        bytesize: raw_body.bytesize,
        raw_hex: raw_hex,
        raw_body: raw_body,
        content_type: content_type,
        declared_charset: declared_charset,
        generation: generation,
        ticket_id: ticket_id,
        status: status,
        fields: fields,
        error: error,
        received_at: received_at&.iso8601
      }
    end
  end

  # Collects every request a desk received, separately from the other desk.
  class Recorder
    attr_reader :records

    def initialize(desk_name)
      @desk_name = desk_name
      @records = []
      @seq = 0
    end

    def next_seq
      @seq += 1
    end

    def add(record)
      @records << record
      record
    end

    def bodies
      @records.map(&:raw_body)
    end

    def field_readbacks
      @records.select { |record| record.fields }.map(&:fields)
    end

    def generations
      @records.map(&:generation)
    end
  end

  # Shared prepare-ticket registry between the validation and registration
  # doubles.  Tickets are value objects stored by id; the registration desk
  # marks a ticket used when it creates the first ledger item for it.
  class TicketRegistry
    def initialize
      @tickets = {}
      @mutex = Mutex.new
    end

    def issue(attributes)
      ticket = Ticket.new(
        id: "TKT-#{SecureRandom.hex(6)}",
        status: 'issued',
        **attributes
      )
      @mutex.synchronize { @tickets[ticket.id] = ticket }
      ticket
    end

    def fetch(id)
      @mutex.synchronize { @tickets[id] }
    end

    def mark_used(id, item_id)
      @mutex.synchronize do
        ticket = @tickets[id]
        ticket.status = 'used' if ticket
        ticket.item_id = item_id if ticket
        ticket
      end
    end

    def invalidate(id)
      @mutex.synchronize do
        ticket = @tickets[id]
        ticket.status = 'invalid' if ticket
        ticket
      end
    end

    def all
      @mutex.synchronize { @tickets.values.dup }
    end
  end

  # The canonical local fixture described by the task: two duplicate
  # +温度+ controls (21, 22), a disabled control carrying a snowman and two
  # submit buttons; the second button's value (snowman) only round-trips in
  # UTF-8 and carries its own +formaction+.
  module FixtureForm
    HTML = <<~HTML.freeze
      <!DOCTYPE html>
      <html lang="zh-CN">
      <head>
        <meta charset="utf-8">
        <title>设备台账</title>
      </head>
      <body>
        <h1>设备台账登记</h1>
        <form id="device-ledger" name="device_ledger" method="POST"
              action="http://registry.double/ledger/register"
              accept-charset="UTF-8">
          <p>
            <label>温度
              <input type="text" name="温度" value="21" id="temperature-1">
            </label>
          </p>
          <p>
            <label>温度
              <input type="text" name="温度" value="22" id="temperature-2">
            </label>
          </p>
          <p>
            <label>已停用雪人控件
              <input type="text" name="frozen_snowman" value="☃" disabled="disabled"
                     id="frozen-snowman">
            </label>
          </p>
          <p>
            <input type="submit" name="commit" value="普通" id="btn-normal">
            <input type="submit" name="commit" value="☃" id="btn-utf8"
                   formaction="http://registry.double/ledger/register-utf8">
          </p>
        </form>
      </body>
      </html>
    HTML

    NORMAL_BUTTON_VALUE = '普通'
    UTF8_ONLY_BUTTON_VALUE = '☃'
    DISABLED_SNOWMAN_VALUE = '☃'
    TEMPERATURE_NAME = '温度'
    TEMPERATURE_VALUES = %w[21 22].freeze
  end

  # A local double for one ledger desk (旧登记台 or 校验台).  It is transport
  # agnostic: {#handle} takes a {DoubleRequest} and returns a {DoubleResponse};
  # {InProcessTransport} and the WEBrick adapter both call it.
  class DoubleDesk
    attr_reader :name, :role, :recorder, :registry, :items,
                :generation, :charsets, :max_body_bytes

    def initialize(name:, role: 'desk', charsets:, max_body_bytes: 16_384,
                   generation: 1, registry: nil)
      @name = name
      @role = role
      @charsets = Array(charsets).map { |charset| Mechanize::Ledger.canonical_charset(charset) }
      @max_body_bytes = max_body_bytes
      @generation = generation.to_i
      @registry = registry || TicketRegistry.new
      @recorder = Recorder.new(name)
      @items = []
      @item_seq = 0
    end

    # Protocol generation change: the desk starts announcing a new generation
    # and (optionally) a new charset allowlist and body limit.  Existing
    # tickets bound to the old generation are rejected at submit time.
    def change_generation!(generation:, charsets: nil, max_body_bytes: nil)
      @generation = generation.to_i
      @charsets = Array(charsets).map { |charset| Mechanize::Ledger.canonical_charset(charset) } if charsets
      @max_body_bytes = max_body_bytes if max_body_bytes
      @generation
    end

    def capabilities
      {
        'desk' => @name,
        'role' => @role,
        'generation' => @generation,
        'charsets' => @charsets.dup,
        'charset_priority' => @charsets.dup,
        'max_body_bytes' => @max_body_bytes,
        'endpoints' => {
          'capabilities' => '/ledger/capabilities',
          'prepare' => '/ledger/prepare',
          'submit' => '/ledger/submit'
        }
      }
    end

    def handle(request)
      uri = URI.parse(request.path.to_s)
      path = uri.path
      raw_body = request.body.to_s.b
      encoding_header = request.header(PROTOCOL_HEADER_ENCODING) ||
                        charset_from_content_type(request.header('content-type'))
      ticket_id = request.header(PROTOCOL_HEADER_TICKET)

      record = DeskRecord.new(
        seq: @recorder.next_seq,
        desk: @name,
        method: request.method.to_s.upcase,
        target: request.path.to_s,
        host: request.header('host'),
        raw_body: raw_body,
        content_type: request.header('content-type'),
        declared_charset: encoding_header,
        generation: @generation,
        ticket_id: ticket_id,
        received_at: Time.now.utc
      )
      @recorder.add(record)

      case [record.method, path]
      when ['GET', '/ledger/capabilities']
        write_json(200, capabilities, record)
      when ['POST', '/ledger/prepare']
        handle_prepare(record, raw_body, encoding_header)
      when ['POST', '/ledger/submit'],
           ['POST', '/ledger/register'],
           ['POST', '/ledger/register-utf8']
        handle_submit(record, raw_body, encoding_header, ticket_id)
      else
        write_json(404, { 'error' => 'not_found', 'path' => path }, record)
      end
    rescue EncodingError => error
      record.error = 'decode_error'
      write_json(400, { 'error' => 'decode_error', 'message' => error.message }, record)
    rescue StandardError => error
      record.error = error.class.name
      write_json(500, { 'error' => 'double_error', 'message' => "#{error.class}: #{error.message}" }, record)
    end

    # Optional real WEBrick adapter for environments where binding loopback
    # sockets is permitted.  The socket-free InProcessTransport is the default
    # for the bundled scenario and tests.
    def serve_webrick(host: '127.0.0.1', port: 0)
      require 'webrick'

      server = WEBrick::HTTPServer.new(
        BindAddress: host,
        Port: port,
        Logger: WEBrick::Log.new(nil, WEBrick::Log::ERROR),
        AccessLog: []
      )
      desk = self
      server.mount_proc('/') do |req, res|
        headers = {}
        req.each_header { |key, value| headers[key] = value }
        request = DoubleRequest.new(
          method: req.request_method,
          path: req.request_uri.to_s,
          headers: headers,
          body: req.body || String.new
        )
        response = desk.handle(request)
        res.code = response.status
        response.headers.each { |key, value| res[key] = value }
        res.body = response.body
      end
      server
    end

    private

    def handle_prepare(record, raw_body, encoding_header)
      if @max_body_bytes.positive? && raw_body.bytesize > @max_body_bytes
        record.error = 'body_too_large'
        return write_json(413, {
          'error' => 'body_too_large',
          'actual_bytes' => raw_body.bytesize,
          'limit_bytes' => @max_body_bytes,
          'current' => capabilities
        }, record)
      end

      charset = require_allowed_charset(encoding_header, record)
      return charset if charset.is_a?(DoubleResponse)

      pairs = WireCodec.read_pairs(raw_body, charset)
      record.fields = pairs
      record.declared_charset = Mechanize::Ledger.canonical_charset(charset)

      ticket = @registry.issue(
        generation: @generation,
        encoding: record.declared_charset,
        body_sha256: Digest::SHA256.hexdigest(raw_body),
        fields: pairs
      )

      write_json(200, {
        'ok' => true,
        'desk' => @name,
        'generation' => @generation,
        'encoding' => record.declared_charset,
        'fields' => pairs,
        'ticket' => ticket.to_h
      }, record)
    end

    def handle_submit(record, raw_body, encoding_header, ticket_id)
      unless ticket_id && !ticket_id.empty?
        record.error = 'ticket_required'
        return write_json(400, { 'error' => 'ticket_required' }, record)
      end

      ticket = @registry.fetch(ticket_id)
      unless ticket
        record.error = 'unknown_ticket'
        return write_json(404, { 'error' => 'unknown_ticket', 'ticket_id' => ticket_id }, record)
      end

      charset = require_allowed_charset(encoding_header, record)
      return charset if charset.is_a?(DoubleResponse)
      charset_token = Mechanize::Ledger.canonical_charset(charset)
      record.declared_charset = charset_token

      if ticket.generation != @generation || !@charsets.any? { |c| Mechanize::Ledger.same_charset?(c, ticket.encoding) }
        record.error = 'ticket_superseded'
        @registry.invalidate(ticket.id)
        return write_json(409, {
          'error' => 'ticket_superseded',
          'reason' => 'protocol_generation_changed',
          'ticket_id' => ticket.id,
          'ticket_generation' => ticket.generation,
          'ticket_encoding' => ticket.encoding,
          'current' => capabilities
        }, record)
      end

      digest = Digest::SHA256.hexdigest(raw_body)
      if digest != ticket.body_sha256 || !Mechanize::Ledger.same_charset?(charset_token, ticket.encoding)
        record.error = 'body_or_encoding_changed'
        return write_json(409, {
          'error' => 'body_or_encoding_changed',
          'ticket_id' => ticket.id,
          'ticket_encoding' => ticket.encoding,
          'sent_encoding' => charset_token,
          'expected_body_sha256' => ticket.body_sha256,
          'actual_body_sha256' => digest
        }, record)
      end

      pairs = WireCodec.read_pairs(raw_body, charset)
      record.fields = pairs

      if ticket.status == 'used' && ticket.item_id && item = @items.find { |entry| entry[:id] == ticket.item_id }
        return write_json(200, {
          'ok' => true,
          'duplicate' => true,
          'desk' => @name,
          'generation' => @generation,
          'item' => item,
          'fields' => pairs
        }, record)
      end

      @item_seq += 1
      item = {
        id: format('ITEM-%04d', @item_seq),
        desk: @name,
        ticket_id: ticket.id,
        generation: @generation,
        encoding: charset_token,
        target: record.target,
        fields: pairs,
        body_sha256: digest,
        received_at: Time.now.utc.iso8601
      }
      @items << item
      @registry.mark_used(ticket.id, item[:id])

      write_json(201, {
        'ok' => true,
        'duplicate' => false,
        'desk' => @name,
        'generation' => @generation,
        'item' => item,
        'fields' => pairs
      }, record)
    end

    # Returns the canonical charset token, or a DoubleResponse rejection when
    # the request did not declare a charset currently approved by this desk.
    def require_allowed_charset(encoding_header, record)
      if encoding_header.nil? || encoding_header.empty?
        record.error = 'missing_encoding'
        return write_json(400, { 'error' => 'missing_encoding', 'current' => capabilities }, record)
      end

      token = Mechanize::Ledger.canonical_charset(encoding_header)
      unless @charsets.any? { |announced| Mechanize::Ledger.same_charset?(announced, token) }
        record.error = 'charset_not_allowed'
        return write_json(415, {
          'error' => 'charset_not_allowed',
          'declared' => encoding_header,
          'current' => capabilities
        }, record)
      end

      token
    end

    def charset_from_content_type(content_type)
      return nil unless content_type
      match = content_type.match(/charset\s*=\s*("?)([^";]+)\1/i)
      match ? match[2] : nil
    end

    def write_json(status, payload, record)
      record.status = status
      DoubleResponse.new(
        status: status,
        headers: { 'Content-Type' => 'application/json; charset=utf-8' },
        body: JSON.generate(payload)
      )
    end
  end
end
