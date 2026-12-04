# frozen_string_literal: true

require 'json'
require 'net/http'
require 'stringio'
require 'uri'

require 'mechanize/ledger/double_desk'

module Mechanize::Ledger
  # Socket-free transport that delivers real Mechanize/Net::HTTP requests to
  # {DoubleDesk} instances in-process.  It installs the same Net::HTTP hooks
  # Mechanize's own test case uses (no sockets are opened), while the request
  # still travels through the full agent stack: headers, body, Content-Length
  # and response parsing are all genuine.
  class InProcessTransport
    FIXTURE_HOST = 'fixture.double'

    class << self
      def install!
        @instance ||= new
        @instance.install_patches!
        @instance
      end

      def active
        @instance
      end
    end

    attr_reader :router, :fixture_html, :fixture_content_type

    def initialize
      @router = {}
      @fixture_html = FixtureForm::HTML
      @fixture_content_type = 'text/html; charset=utf-8'
      @patches_installed = false
    end

    def mount(host, desk)
      @router[host.to_s.downcase] = desk
    end

    def serve_fixture(html = FixtureForm::HTML, content_type: 'text/html; charset=utf-8')
      @fixture_html = html
      @fixture_content_type = content_type
    end

    def desk_for(host)
      @router[host.to_s.downcase]
    end

    def patches_installed?
      @patches_installed
    end

    def install_patches!
      return if @patches_installed

      transport = self
      Net::HTTP.class_eval do
        alias_method :ledger_double_do_start, :do_start unless method_defined?(:ledger_double_do_start)
        define_method(:do_start) { @started = true }

        alias_method :ledger_double_request, :request unless method_defined?(:ledger_double_request)
        define_method(:request) do |request, *data, &block|
          transport.dispatch(self, request, &block)
        end
      end

      @patches_installed = true
    end

    def uninstall!
      return unless @patches_installed

      Net::HTTP.class_eval do
        alias_method :request, :ledger_double_request
        alias_method :do_start, :ledger_double_do_start
      end
      @patches_installed = false
    end

    def dispatch(_http, request, &block)
      target = request.path.to_s
      uri = URI.parse(target) rescue URI.parse('/')
      host = request['Host'].to_s.split(':').first.to_s.downcase

      headers = {}
      request.each_header { |key, value| headers[key] = value }

      request_body = request.body
      body = if request_body.respond_to?(:read)
               request_body.read
             else
               request_body.to_s
             end

      response =
        if host == FIXTURE_HOST || uri.path == '/ledger.html'
          DoubleResponse.new(
            status: 200,
            headers: { 'Content-Type' => @fixture_content_type },
            body: @fixture_html
          )
        elsif desk = desk_for(host)
          desk.handle(DoubleRequest.new(
                        method: request.method,
                        path: target,
                        headers: headers,
                        body: body
                      ))
        else
          DoubleResponse.new(
            status: 502,
            headers: { 'Content-Type' => 'application/json; charset=utf-8' },
            body: JSON.generate({ 'error' => 'no_double_for_host', 'host' => host, 'path' => uri.path })
          )
        end

      build_net_http_response(request, response, &block)
    end

    private

    def build_net_http_response(request, response, &block)
      response_class = Net::HTTPResponse::CODE_TO_OBJ[response.status.to_s] || Net::HTTPOK
      http_response = response_class.new('1.1', response.status.to_s, '')

      response.headers.each do |key, value|
        http_response[key] = value
      end
      http_response['Content-Length'] = response.body.bytesize.to_s unless http_response['Content-Length']

      http_response.instance_variable_set(:@socket, Net::BufferedIO.new(StringIO.new(response.body)))
      body_permitted = request.respond_to?(:response_body_permitted?) &&
                       request.response_body_permitted? &&
                       response_class.body_permitted?
      http_response.instance_variable_set(:@body_exist, body_permitted)

      yield http_response if block_given?
      http_response
    end
  end

  # Wires the two local desks (旧登记台 + 校验台) and the fixture page behind
  # stable loopback-style host names on the socket-free transport.
  class DoubleNetwork
    REGISTRATION_HOST = 'registry.double'
    VALIDATION_HOST = 'validator.double'
    FIXTURE_URL = "http://#{InProcessTransport::FIXTURE_HOST}/ledger.html"
    REGISTRATION_BASE = "http://#{REGISTRATION_HOST}"
    VALIDATION_BASE = "http://#{VALIDATION_HOST}"

    attr_reader :transport, :registration, :validation, :registry

    def initialize(charsets: %w[Windows-31J UTF-8],
                   registration_charsets: nil,
                   validation_charsets: nil,
                   max_body_bytes: 16_384,
                   registration_generation: 1,
                   validation_generation: 1,
                   fixture_html: FixtureForm::HTML)
      @registry = TicketRegistry.new
      @registration = DoubleDesk.new(
        name: 'registration',
        role: '旧登记台',
        charsets: registration_charsets || charsets,
        max_body_bytes: max_body_bytes,
        generation: registration_generation,
        registry: @registry
      )
      @validation = DoubleDesk.new(
        name: 'validation',
        role: '校验台',
        charsets: validation_charsets || charsets,
        max_body_bytes: max_body_bytes,
        generation: validation_generation,
        registry: @registry
      )

      @transport = InProcessTransport.install!
      @transport.serve_fixture(fixture_html)
      @transport.mount(REGISTRATION_HOST, @registration)
      @transport.mount(VALIDATION_HOST, @validation)
    end

    def shutdown
      @transport.uninstall!
    end
  end
end
