# frozen_string_literal: true

module Requests
  module Plugins
    module PushPromise
      def test_plugin_push_promise_get
        start_test_servlet(PushPromiseServer, num_promises: 2) do |server|
          uri = "#{server.origin}/"
          session = HTTPX.plugin(:push_promise).with(ssl: { verify_mode: OpenSSL::SSL::VERIFY_NONE })
          parent, child1, child2 = session.get(uri, "#{uri}0", "#{uri}1")
          verify_status(parent, 200)
          verify_status(child1, 200)
          verify_status(child2, 200)
          verify_header(child1.headers, "x-http2-push", "1")
          verify_header(child2.headers, "x-http2-push", "1")
          assert child1.pushed?
          assert child2.pushed?
        end
      end

      def test_plugin_push_promise_settings_enable_push_0
        start_test_servlet(PushPromiseServer) do |server|
          uri = "#{server.origin}/"
          session = HTTPX.plugin(:push_promise).with(http2_settings: { settings_enable_push: 0 },
                                                     ssl: { verify_mode: OpenSSL::SSL::VERIFY_NONE })
          parent, child = session.get(uri, "#{uri}0")
          verify_status(parent, 200)
          verify_status(child, 200)
          verify_no_header(child.headers, "x-http2-push")
          assert !child.pushed?
        end
      end

      def test_plugin_push_promise_concurrent
        start_test_servlet(PushPromiseServer) do |server|
          uri = "#{server.origin}/"
          session = HTTPX.plugin(:push_promise).with(max_concurrent_requests: 100, ssl: { verify_mode: OpenSSL::SSL::VERIFY_NONE })
          parent, child = session.get(uri, "#{uri}0")
          verify_status(parent, 200)
          verify_status(child, 200)
          verify_no_header(child.headers, "x-http2-push")
          assert !child.pushed?
        end
      end

      def test_plugin_push_promise_matches_configured_request_headers
        start_test_servlet(VersionedPushPromiseServer, push_script: [{ edition: "east", body: "EAST" }]) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          west, east = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "east" } }]
          )
          verify_status(west, 200)
          verify_status(east, 200)
          assert !west.pushed?
          assert east.pushed?
          assert_equal "EAST", east.body.to_s
          # the east request never left on its own stream; only west did
          assert_equal ["west"], server.received_requests.map { |_, h| h["x-edition"] }
        end
      end

      def test_plugin_push_promise_does_not_match_unrelated_version
        start_test_servlet(VersionedPushPromiseServer, push_script: [{ edition: "east", body: "EAST" }]) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          west, other = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "north" } }]
          )
          verify_status(west, 200)
          verify_status(other, 200)
          assert !west.pushed?
          assert !other.pushed?
          assert_includes server.refusals, :refused_stream
        end
      end

      def test_plugin_push_promise_requeues_when_push_aborts_before_response
        start_test_servlet(
          VersionedPushPromiseServer,
          push_script: [{ edition: "east", abort: true }, { edition: "east", body: "EAST" }]
        ) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          west, east = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "east" } }]
          )
          verify_status(east, 200)
          assert east.pushed?
          assert_equal "EAST", east.body.to_s
          # the aborted push must not have caused a duplicate normal fetch
          assert_equal ["west"], server.received_requests.map { |_, h| h["x-edition"] }
        end
      end

      def test_plugin_push_promise_falls_back_to_normal_request_when_push_aborts
        start_test_servlet(VersionedPushPromiseServer, push_script: [{ edition: "east", abort: true }]) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          west, east = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "east" } }]
          )
          verify_status(west, 200)
          verify_status(east, 200)
          assert !east.pushed?
          # both requests ran on their own streams, west first, keeping their headers
          assert_equal [[1, "west"], [3, "east"]],
                       server.received_requests.map { |id, h| [id, h["x-edition"]] }
        end
      end

      def test_plugin_push_promise_distinguishes_absent_header_from_empty_value
        start_test_servlet(
          VersionedPushPromiseServer,
          push_script: [{ omit_edition: true, body: "ABSENT" }, { edition: "", body: "EMPTY" }]
        ) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          _west, empty = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "" } }]
          )
          verify_status(empty, 200)
          assert empty.pushed?
          assert_equal "EMPTY", empty.body.to_s
          assert_includes server.refusals, :refused_stream
        end
      end

      def test_plugin_push_promise_keeps_method_and_unpaired_headers
        start_test_servlet(
          VersionedPushPromiseServer,
          push_script: [
            { edition: "west", method: "POST" },
            { edition: "west", body: "WPUSH" },
          ]
        ) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          requests = [
            session.build_request("GET", uri, headers: { "x-edition" => "west" }),
            session.build_request("GET", uri, headers: { "x-edition" => "west", "x-token" => "mine" }),
          ]
          _west, target = session.request(*requests)
          verify_status(target, 200)
          assert target.pushed?
          assert_equal "WPUSH", target.body.to_s
          assert_equal "GET", requests[1].verb
          assert_equal "mine", requests[1].headers["x-token"]
          assert_includes server.refusals, :refused_stream
        end
      end

      def test_plugin_push_promise_requires_scheme_authority_path_match
        start_test_servlet(
          VersionedPushPromiseServer,
          push_script: [
            { edition: "west", path: "/elsewhere" },
            { edition: "west", scheme: "http" },
            { edition: "west", authority: "other.example" },
          ]
        ) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          _west, target = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "west" } }]
          )
          assert_equal [:refused_stream, :refused_stream, :refused_stream], server.refusals
          verify_status(target, 200)
          assert !target.pushed?
        end
      end

      def test_plugin_push_promise_claims_first_identical_pending_request
        start_test_servlet(VersionedPushPromiseServer, push_script: [{ edition: "west", body: "PUSH" }]) do |server|
          uri = "#{server.origin}#{VersionedPushPromiseServer::PUSH_PATH}"
          session = push_session
          responses = session.get(
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "west" } }],
            [uri, { headers: { "x-edition" => "west" } }]
          )
          assert_equal [false, true, false], responses.map { |response| !!response.pushed? }
          # parent stream plus the one leftover request sent normally
          assert_equal [1, 3], server.received_requests.map(&:first)
        end
      end

      private

      def push_session
        HTTPX.plugin(:push_promise).with(
          push_promise_headers: %w[x-edition],
          ssl: { verify_mode: OpenSSL::SSL::VERIFY_NONE }
        )
      end

      def push_origin
        "https://nghttp2.org"
      end

      def push_html_uri
        "#{push_origin}/"
      end

      def push_css_uri
        "#{push_origin}/stylesheets/screen.css"
      end
    end
  end
end
