require "spec_helper"

# Local batch-read double: it records the actual key sets handed to the
# underlying store so specs can observe real request batching without changing
# how existing BatchLoader callbacks are registered.
class BatchReadDouble
  attr_reader :requests

  def initialize(source)
    @source = source
    @requests = []
  end

  def read(keys)
    @requests << keys.dup
    keys.each_with_object({}) do |key, memo|
      memo[key] = @source[key] if @source.key?(key)
    end
  end

  def reset
    @requests = []
  end
end

RSpec.describe BatchLoader, "nested batching" do
  # Catalog of cleaned parts: C is present but its direct value is an empty string.
  let(:catalog_source) { BatchReadDouble.new(A: "catalog-A", D: "catalog-D", C: "") }

  # Sorting-zone config: every zone needs one more catalog entry to have a value.
  let(:zone_source) { BatchReadDouble.new(B: :A, E: :C) }

  let(:zone_default) { "zone-default" }

  def catalog_lazy(key)
    source = catalog_source
    BatchLoader.for(key).batch do |keys, loader|
      source.read(keys).each do |catalog_key, value|
        zone_lazy(:B).__sync if catalog_key == :A
        zone_lazy(:E).__sync if catalog_key == :D
        loader.call(catalog_key, value)
      end
    end
  end

  def zone_lazy(key)
    source = zone_source
    BatchLoader.for(key).batch(default_value: zone_default) do |keys, loader|
      source.read(keys).each do |zone_key, catalog_key|
        catalog_value = catalog_lazy(catalog_key).__sync
        loader.call(zone_key, "zone-#{zone_key}:#{catalog_value.inspect}")
      end
    end
  end

  def read_tally
    (catalog_source.requests + zone_source.requests).flatten.tally
  end

  def sync_cycle
    yield
    nil
  rescue BatchLoader::CyclicDependencyError => error
    error
  end

  shared_examples "resolves the cycle without harming sibling keys" do
    it "resolves D and C and reports one shared key-level cycle for A and B" do
      a = catalog_lazy(:A)
      d = catalog_lazy(:D)

      sync_cycle { first_sync.call(a, d) }

      a_error = sync_cycle { a.__sync }
      b_error = sync_cycle { zone_lazy(:B).__sync }

      expect(a_error).to be_a(BatchLoader::CyclicDependencyError)
      expect(a_error).to be(b_error)
      expect(a_error.path.map { |_block_key, item| item }).to eq([:A, :B, :A])
      expect(a_error.message).to include(":A -> :B -> :A")

      expect(d.__sync).to eq("catalog-D")
      expect(catalog_lazy(:C).__sync).to eq("")
    end

    it "reads every actual key from the underlying store only once" do
      a = catalog_lazy(:A)
      d = catalog_lazy(:D)

      sync_cycle { first_sync.call(a, d) }
      sync_cycle { a.__sync }
      sync_cycle { zone_lazy(:B).__sync }
      catalog_lazy(:C).__sync

      expect(read_tally).to include(A: 1, B: 1, C: 1, D: 1, E: 1)
      expect(read_tally.values).to all(eq(1))
    end
  end

  context "when the first sync starts from D" do
    let(:first_sync) { ->(_a, d) { d.__sync } }
    include_examples "resolves the cycle without harming sibling keys"
  end

  context "when the first sync starts from A" do
    let(:first_sync) { ->(a, _d) { a.__sync } }
    include_examples "resolves the cycle without harming sibling keys"
  end

  it "treats an empty string as a found value instead of the default" do
    expect(catalog_lazy(:C).__sync).to eq("")
    expect(catalog_source.requests.flatten).to eq([:C])
  end

  it "keeps entries registered in the same batch independent of each other" do
    a = catalog_lazy(:A)
    d = catalog_lazy(:D)

    expect { a.__sync }.to raise_error(BatchLoader::CyclicDependencyError)
    expect(d.__sync).to eq("catalog-D")
  end

  it "continues with the configured default for a normal missing item instead of a cycle" do
    missing_zone_source = BatchReadDouble.new(B: :MISSING)
    allow(zone_source).to receive(:read) { |keys| missing_zone_source.read(keys) }

    expect(zone_lazy(:B).__sync).to eq("zone-B:nil")
    expect(catalog_lazy(:MISSING).__sync).to be_nil
  end

  it "returns the batch default value when the underlying store has no entry" do
    expect(zone_lazy(:UNKNOWN_ZONE).__sync).to eq(zone_default)
  end

  it "batches ordinary cross-batch lookups in one underlying request per source" do
    expect(zone_lazy(:E).__sync).to eq('zone-E:""')

    expect(zone_source.requests).to eq([[:E]])
    expect(catalog_source.requests).to eq([[:C]])
  end
end
