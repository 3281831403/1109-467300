# frozen_string_literal: true

module HTTPX
  module Plugins
    #
    # This plugin adds support for HTTP/2 Push responses.
    #
    # In order to benefit from this, requests are sent one at a time, so that
    # no push responses are received after corresponding request has been sent.
    #
    # A push promise only replaces a pending request when it targets the same
    # +:scheme+, +:authority+, +:path+ and +:method+, and when every request
    # header configured via the +:push_promise_headers+ option matches (a header
    # missing from the push is not the same as a header pushed with an empty
    # value). Pending requests are claimed in registration order, and the push
    # never mutates the request it replaces: its own method and the headers not
    # taking part in the matching are preserved.
    #
    # https://gitlab.com/os85/httpx/wikis/Server-Push
    #
    module PushPromise
      def self.extra_options(options)
        options.merge(
          http2_settings: { settings_enable_push: 1 },
          max_concurrent_requests: 1,
          push_promise_headers: []
        )
      end

      module OptionsMethods
        private

        def option_push_promise_headers(value)
          Array(value).map { |field| String(field).downcase }.freeze
        end
      end

      module ResponseMethods
        def pushed?
          @__pushed
        end

        def mark_as_pushed!
          @__pushed = true
        end
      end

      module InstanceMethods
        private

        # stream => request tentatively or fully served by a push
        def promised_requests
          @promised_requests ||= {}
        end

        # request => registration order among the requests seen while pending
        def promise_request_orders
          @promise_request_orders ||= {}
        end

        def promise_order_counter
          @promise_order_counter ||= 0
        end

        def on_promise(parser, stream)
          stream.on(:promise_headers) do |h|
            __on_promise_request(parser, stream, h)
          end
          stream.on(:headers) do |h|
            __on_promise_response(parser, stream, h)
          end
          stream.on(:close) do |error|
            __on_promise_close(parser, stream, error)
          end
        end

        def __on_promise_request(parser, stream, h)
          log(level: 1, color: :yellow) do
            # simplecov:disable
            h.map { |k, v| "#{stream.id}: -> PROMISE HEADER: #{k}: #{v}" }.join("\n")
            # simplecov:enable
          end
          headers = @options.headers_class.new(h)

          request = __find_pending_request(parser, headers)
          unless request
            # no pending request can be served by this push, reject it and
            # leave the pending queue untouched.
            stream.refuse
            return
          end

          promised_requests[stream] = request
          parser.pending.delete(request)
          parser.streams[request] = stream
          request.transition(:done)
        end

        def __on_promise_response(parser, stream, h)
          request = promised_requests[stream]
          return unless request

          parser.__send__(:on_stream_headers, stream, request, h)

          # malformed response headers do not assign a response; the parser
          # defers the stream error. Detach the stream so that the subsequent
          # :close does not requeue the request, and let the error handling
          # surface the failure instead.
          response = request.response
          unless response
            promised_requests.delete(stream)
            return
          end

          response.mark_as_pushed!
          stream.on(:data, &parser.method(:on_stream_data).curry(3)[stream, request])
        end

        def __on_promise_close(parser, stream, error)
          request = promised_requests.delete(stream)
          return unless request

          if request.response
            # the push delivered (or started delivering) a response, hand the
            # lifecycle back to the regular stream close handling.
            parser.__send__(:on_stream_close, stream, request, error)
            return
          end

          # the push was closed before any response header was received.
          # give the request its original turn in the pending queue instead of
          # surfacing a stream error, so that it is sent as a normal request.
          __requeue_pending_request(parser, request)
        end

        def __find_pending_request(parser, promise_headers)
          method = promise_headers[":method"]

          return unless method

          __index_pending_orders(parser)

          parser.pending.find do |request|
            __promise_matches_request?(request, promise_headers, method)
          end
        end

        def __promise_matches_request?(request, promise_headers, method)
          return false unless request.verb == method
          return false unless promise_headers[":scheme"] == request.scheme
          return false unless promise_headers[":authority"] == request.authority
          return false unless promise_headers[":path"] == request.path

          @options.push_promise_headers.all? do |name|
            __header_presence(promise_headers, name) == __header_presence(request.headers, name)
          end
        end

        # assigns a stable registration order to pending requests the first
        # time the plugin sees them.
        def __index_pending_orders(parser)
          parser.pending.each do |request|
            next if promise_request_orders.key?(request)

            @promise_order_counter = promise_order_counter + 1
            promise_request_orders[request] = @promise_order_counter
          end
        end

        # distinguishes a header which is not provided from one which is
        # explicitly set to an empty value.
        def __header_presence(headers, name)
          return :__absent__ unless headers.key?(name)

          headers[name].to_s
        end

        def __requeue_pending_request(parser, request)
          parser.streams.delete(request)
          request.transition(:idle)

          order = promise_request_orders.fetch(request)
          insert_at = parser.pending.index do |pending_request|
            promise_request_orders.fetch(pending_request, Float::INFINITY) > order
          end

          if insert_at
            parser.pending.insert(insert_at, request)
          else
            parser.pending << request
          end
        end
      end
    end
    register_plugin(:push_promise, PushPromise)
  end
end
