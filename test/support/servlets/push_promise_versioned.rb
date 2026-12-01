# frozen_string_literal: true

require_relative "test"

# HTTP/2 receiver which pushes versioned representations of the same path.
#
# +push_script+ describes the promises emitted on the parent (first) stream,
# in order. Each entry is a hash:
#
#   { edition: "east" }              # completed push carrying x-edition: east
#   { edition: "east", abort: true } # reserved, then closed before response headers
#   { omit_edition: true }           # push without the x-edition header
#   { method: "POST" }               # push with a different :method
#
# It also records the requests which actually reached the server on their own
# stream (+received_requests+) and the RST_STREAM reasons the client sent back
# for rejected pushes (+refusals+).
class VersionedPushPromiseServer < TestHTTP2Server
  using HTTPX::URIExtensions

  PUSH_PATH = "/versioned"

  attr_reader :received_requests, :refusals

  def initialize(push_script: [], **kw)
    super(**kw)
    @push_script = push_script
    @received_requests = []
    @refusals = []
  end

  private

  # The http-2 gem shares the last stream id counter between server-initiated
  # push streams (even ids) and received client streams (odd ids), so a normal
  # request following a push is wrongly rejected as out of order. Real servers
  # order client and server streams independently.
  def new_http2_parser
    Class.new(::HTTP2::Server) do
      def verify_stream_order(id)
        return unless id.odd?

        connection_error(msg: "Stream ID smaller than previous") if @last_odd_stream_id.to_i >= id

        @last_odd_stream_id = id
      end
    end.new
  end

  def handle_connection(conn, sock)
    conn.on(:frame_received) do |frame|
      @refusals << frame[:error] if frame[:type] == :rst_stream
    end
    super
  end

  def handle_stream(_sock, conn, stream)
    stream.on(:headers) { |headers| @received_requests << [stream.id, headers.to_h] }
    super
  end

  def handle_request(conn, stream)
    return super if conn.remote_settings.settings_enable_push.zero?

    if stream.id != 1
      # requests which the client sends on their own stream get a generic reply
      response = "NORMAL #{stream.id}"
      stream.headers({
                       ":status" => "200",
                       "content-length" => response.bytesize.to_s,
                       "content-type" => "text/plain",
                     }, end_stream: false)
      stream.data(response)
      return
    end

    parent_body = "PARENT"
    stream.headers({
                     ":status" => "200",
                     "content-length" => parent_body.bytesize.to_s,
                     "content-type" => "text/plain",
                   }, end_stream: false)

    emit_promises(stream)

    stream.data(parent_body)
  end

  def emit_promises(stream)
    @push_script.each do |instruction|
      head = {
        ":method" => instruction[:method] || "GET",
        ":scheme" => instruction[:scheme] || "https",
        ":path" => instruction[:path] || PUSH_PATH,
        ":authority" => instruction[:authority] || URI(origin).authority,
      }
      head["x-edition"] = instruction[:edition] unless instruction[:omit_edition]

      if instruction[:abort]
        stream.promise(head) { |push| push.close(:cancel) }
        next
      end

      stream.promise(head) do |push|
        body = instruction[:body] || "PUSH #{instruction[:edition]}"
        push.headers({
                       ":status" => "200",
                       "content-type" => "text/plain",
                       "content-length" => body.bytesize.to_s,
                       "x-http2-push" => "1",
                     })
        push.data(body)
      end
    end
  end
end
