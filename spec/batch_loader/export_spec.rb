require "spec_helper"

RSpec.describe BatchLoader::Export do
  class StreamingTestBody
    attr_reader :closed

    def initialize(&block)
      @block = block
      @closed = false
    end

    def each
      @block.call(->(chunk) { yield chunk })
    end

    def close
      @closed = true
    end

    def closed?
      @closed
    end
  end

  let(:queries) { Hash.new(0) }
  let(:ledger_block) do
    queries = self.queries
    proc do |items, loader, args|
      ledger = args[:export].ledger
      queries[ledger] += 1
      items.each { |item| loader.call(item, "#{ledger}:#{item}") }
    end
  end

  def app_for(body: nil)
    lambda do |_env|
      handles = 3.times.map { BatchLoader.for(17).batch(key: :slot, &ledger_block) }
      [200, {"content-type" => "text/plain"}, (body && body.call(handles)) || chunks_body(handles)]
    end
  end

  def chunks_body(handles)
    StreamingTestBody.new do |emit|
      handles.each do |handle|
        emit.call(handle.__sync)
        Fiber.yield
      end
    end
  end

  def build_chunks_body(handles)
    chunks_body(handles)
  end

  it "keeps interleaved export ledgers isolated and batches once per export" do
    middleware_a = BatchLoader::Middleware.new(app_for)
    middleware_b = BatchLoader::Middleware.new(app_for)

    _, _, body_a = middleware_a.call({"batch_loader.ledger" => "north"})
    _, _, body_b = middleware_b.call({"batch_loader.ledger" => "south"})

    export_a = body_a.export
    export_b = body_b.export
    expect(export_a).not_to equal(export_b)
    expect(export_a.ledger).to eq("north")
    expect(export_b.ledger).to eq("south")

    chunks_a = []
    chunks_b = []
    fiber_a = Fiber.new { body_a.each { |chunk| chunks_a << chunk } }
    fiber_b = Fiber.new { body_b.each { |chunk| chunks_b << chunk } }

    fiber_b.resume
    fiber_a.resume
    fiber_b.resume
    fiber_a.resume
    fiber_b.resume
    fiber_a.resume

    expect(chunks_a).to eq(["north:17", "north:17", "north:17"])
    expect(chunks_b).to eq(["south:17", "south:17", "south:17"])
    expect(queries).to eq("north" => 1, "south" => 1)

    extra = Fiber.new do
      export_a.join { BatchLoader.for(17).batch(key: :slot, &ledger_block).__sync }
    end
    expect(extra.resume).to eq("north:17")
    expect(queries).to eq("north" => 1, "south" => 1)
  end

  it "closes the export scope on body close even before enumeration finishes" do
    bodies = []
    body_builder = lambda do |handles|
      chunks_body(handles).tap { |body| bodies << body }
    end
    middleware = BatchLoader::Middleware.new(app_for(body: body_builder))

    _, _, body = middleware.call({"batch_loader.ledger" => "north"})
    export = body.export

    chunks = []
    fiber = Fiber.new { body.each { |chunk| chunks << chunk } }
    fiber.resume

    expect(chunks).to eq(["north:17"])
    expect(export).to be_open

    body.close

    expect(export).to be_closed
    expect(bodies.first).to be_closed

    expect {
      export.join { BatchLoader.for(17).batch(key: :slot, &ledger_block) }
    }.to raise_error(BatchLoader::ExportClosedError, /already ended/)
  end

  it "does not fall back to another export's ledger for a closed export" do
    middleware = BatchLoader::Middleware.new(app_for)
    _, _, body_a = middleware.call({"batch_loader.ledger" => "north"})
    _, _, body_b = middleware.call({"batch_loader.ledger" => "south"})

    export_a = body_a.export
    export_b = body_b.export
    body_a.close
    expect(export_a).to be_closed

    result = Fiber.new do
      export_b.join do
        begin
          BatchLoader.for(17, export: export_a).batch(key: :slot, &ledger_block)
          :no_error
        rescue BatchLoader::ExportClosedError
          :closed
        end
      end
    end.resume

    expect(result).to eq(:closed)
    expect(export_b).to be_open
  end

  it "closes cleanly when the body was never enumerated" do
    middleware = BatchLoader::Middleware.new(app_for)
    _, _, body = middleware.call({"batch_loader.ledger" => "east"})
    export = body.export

    expect(export).to be_open
    body.close

    expect(export).to be_closed
    expect(BatchLoader::Export.current).to be_nil
  end

  it "keeps the existing per-request lifecycle for non-streaming bodies" do
    app = lambda do |_env|
      BatchLoader.for(1).batch { |items, loader| items.each { |item| loader.call(item, item) } }
      [200, {}, ["ok"]]
    end
    middleware = BatchLoader::Middleware.new(app)
    BatchLoader::Executor.ensure_current

    expect {
      middleware.call({})
    }.to change { BatchLoader::Executor.current }.to(nil)
    expect(BatchLoader::Export.current).to be_nil
  end
end
