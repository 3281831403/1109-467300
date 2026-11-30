# encoding: UTF-8

require 'prometheus/client/reconciliation'
require 'prometheus/client/data_stores/direct_file_store'
require 'stringio'
require 'tmpdir'

Recon = Prometheus::Client::Reconciliation

RSpec.describe Prometheus::Client::Reconciliation do
  def observation(id, label, worker, written_at, value)
    Recon::Observation.new(
      id: id,
      label: label,
      worker: worker,
      written_at: written_at,
      value: value,
    )
  end

  def workers
    [
      Recon::Worker.new(name: "A", offset_min: "0", offset_max: "4"),
      Recon::Worker.new(name: "B", offset_min: "0", offset_max: "4"),
    ]
  end

  def observations
    [
      observation("jia-A", "jia", "A", "10", "12"),
      observation("jia-B", "jia", "B", "11", "7"),
      observation("yi-A", "yi", "A", "12", "3"),
      observation("yi-B", "yi", "B", "13", "0"),
    ]
  end

  def engine(evidence = [])
    Recon::Engine.new(workers: workers, observations: observations, evidence: evidence)
  end

  def possible_map(engine)
    engine.possible_all.transform_values do |candidates|
      candidates.select(&:possible).map { |candidate| candidate.observation.id }
    end
  end

  describe Recon::Number do
    it "keeps decimals exact and renders terminating fractions" do
      expect(Recon::Number.parse("0.1", "x")).to eq(Rational(1, 10))
      expect(Recon::Number.format(Rational(1, 8))).to eq("0.125")
      expect(Recon::Number.format(Rational(1, 3))).to eq("1/3")
      expect(Recon::Number.json_value(Rational(0))).to eq(0)
    end

    it "rejects non-numeric input" do
      expect do
        Recon::Number.parse("x", "offset")
      end.to raise_error(Recon::InputError)
    end
  end

  describe Recon::DifferenceConstraints do
    def constraint(from, to, bound, strict: false, source: nil)
      Recon::DifferenceConstraints::Constraint.new(
        from: from,
        to: to,
        bound: Rational(bound),
        strict: strict,
        source: source,
      )
    end

    it "rejects a strict cycle with zero total bound" do
      system = Recon::DifferenceConstraints.new(
        [constraint("a", "b", 1, strict: true), constraint("b", "a", -1)],
      )
      expect(system.feasible?).to be(false)
    end

    it "accepts the same cycle when one edge is non-strict" do
      system = Recon::DifferenceConstraints.new(
        [constraint("a", "b", 1), constraint("b", "a", -1)],
      )
      expect(system.feasible?).to be(true)
    end

    it "produces an exact witness for a feasible strict system" do
      system = Recon::DifferenceConstraints.new(
        [constraint("a", "b", -1, strict: true)],
      )
      witness = system.witness
      delta = witness["b"] - witness["a"]
      expect(delta).to be < -1
      expect(delta).to be_a(Rational)
    end

    it "reports a minimal infeasible core" do
      system = Recon::DifferenceConstraints.new(
        [
          constraint("a", "b", 3, source: "loose"),
          constraint("a", "b", 2, source: "tight"),
          constraint("b", "a", -3, source: "cycle"),
        ],
      )
      expect(system.feasible?).to be(false)
      expect(system.minimal_conflict.map(&:source)).to contain_exactly("tight", "cycle")
    end
  end

  describe Recon::Engine do
    it "treats a confirmed zero as a real latest value" do
      selection = { "jia" => "jia-B", "yi" => "yi-B" }
      verification = engine.verify(selection)

      expect(verification.feasible).to be(true)
      expect(verification.values).to eq("jia" => Rational(7), "yi" => Rational(0))
    end

    it "accepts either worker per label when there is no evidence" do
      expect(possible_map(engine)).to eq(
        "jia" => ["jia-A", "jia-B"],
        "yi" => ["yi-A", "yi-B"],
      )
    end

    it "rejects the joint board of jia-A and yi-B without evidence" do
      verification = engine.verify("jia" => "jia-A", "yi" => "yi-B")

      expect(verification.feasible).to be(false)
      expect(verification.conflict.map(&:to_s)).to contain_exactly(
        "x[A] - x[B] < -1",
        "x[B] - x[A] < 1",
      )
    end

    it "uses one offset per worker for both labels" do
      verification = engine.verify("jia" => "jia-A", "yi" => "yi-A")
      expect(verification.feasible).to be(true)
      expect(verification.witness["A"]).to eq(verification.witness["A"])
    end

    it "narrows both labels to B after field-confirmed B-after-A evidence" do
      evidence = Recon::Evidence.new(id: "e1", before: "jia-A", after: "jia-B")
      expect(possible_map(engine([evidence]))).to eq(
        "jia" => ["jia-B"],
        "yi" => ["yi-B"],
      )
    end

    it "reports the evidence and card constraints when a signed card conflicts" do
      evidence = Recon::Evidence.new(id: "e1", before: "jia-A", after: "jia-B")
      card = Recon::Evidence.new(
        id: "card-1",
        before: "yi-B",
        after: "yi-A",
        kind: :signature_card,
      )
      audit = engine([evidence]).audit([card])

      expect(audit.base_feasible).to be(true)
      expect(audit.cards_feasible).to be(false)
      expect(audit.card_conflict.map(&:source)).to contain_exactly(
        "evidence:e1",
        "signature_card:card-1",
      )
    end

    it "raises on an unknown observation reference" do
      evidence = Recon::Evidence.new(id: "e1", before: "missing", after: "jia-B")
      expect do
        Recon::Engine.new(workers: workers, observations: observations, evidence: [evidence])
      end.to raise_error(Recon::UnknownReferenceError)
    end
  end

  describe Recon::Document do
    def document_hash
      {
        "workers" => {
          "A" => { "offset_min" => "0", "offset_max" => "4" },
          "B" => { "offset_min" => "0", "offset_max" => "4" },
        },
        "observations" => [
          { "id" => "jia-A", "label" => "jia", "worker" => "A", "written_at" => "10", "value" => "12" },
          { "id" => "jia-B", "label" => "jia", "worker" => "B", "written_at" => "11", "value" => "7" },
        ],
        "evidence" => [],
      }
    end

    it "accepts decimal JSON values as exact rationals" do
      parsed = document_hash
      parsed["workers"]["A"] = { "offset_min" => 0.1, "offset_max" => 4 }
      document = Recon::Document.new(JSON.parse(JSON.generate(parsed), decimal_class: Rational))
      expect(document.worker("A").offset_min).to eq(Rational(1, 10))
    end

    it "rejects an observation without a value" do
      broken = document_hash
      broken["observations"][0].delete("value")
      expect do
        Recon::Document.new(broken)
      end.to raise_error(Recon::InputError, /zero is a value/)
    end

    it "rejects an inverted worker offset range" do
      broken = document_hash
      broken["workers"]["A"] = { "offset_min" => "4", "offset_max" => "0" }
      expect do
        Recon::Document.new(broken)
      end.to raise_error(Recon::InputError, /offset_min exceeds/)
    end
  end

  describe Recon::SignatureCard do
    it "parses a standalone card file" do
      cards = Recon::SignatureCard.parse(
        { "signature_cards" => [{ "id" => "card-1", "before" => "yi-B", "after" => "yi-A" }] },
        path: "card.json",
      )
      expect(cards.first.kind).to eq(:signature_card)
      expect(cards.first.signature).to eq("card.json")
    end
  end

  describe Recon::EvidenceFile do
    it "parses a standalone evidence file" do
      items = Recon::EvidenceFile.parse(
        { "evidence" => [{ "id" => "e1", "before" => "jia-A", "after" => "jia-B" }] },
        path: "evidence.json",
      )
      expect(items.first.kind).to eq(:evidence)
      expect(items.first.signature).to eq("evidence.json")
    end
  end

  describe Recon::CLI do
    let(:root) { File.expand_path("../../..", __dir__) }
    let(:open_batch) { File.join(root, "examples/reconciliation/board-a-b-open.json") }
    let(:sealed_batch) { File.join(root, "examples/reconciliation/board-a-b.json") }
    let(:evidence_file) { File.join(root, "examples/reconciliation/evidence-jia.json") }
    let(:card_file) { File.join(root, "examples/reconciliation/card-conflict.json") }

    def run_cli(*argv)
      out = StringIO.new
      err = StringIO.new
      status = Recon::CLI.start(argv, stdout: out, stderr: err)
      [status, JSON.parse(out.string), err.string]
    end

    it "reports each label's candidates without evidence" do
      status, output, = run_cli("possible", open_batch)
      expect(status).to eq(0)
      expect(output["jia"].select { |row| row["possible"] }.map { |row| row["observation"] })
        .to contain_exactly("jia-A", "jia-B")
    end

    it "rejects a jointly impossible selection with a minimal conflict" do
      status, output, = run_cli("verify", open_batch, "jia=jia-A", "yi=yi-B")
      expect(status).to eq(1)
      expect(output["feasible"]).to be(false)
      expect(output["conflict"].map { |row| row["constraint"] })
        .to contain_exactly("x[A] - x[B] < -1", "x[B] - x[A] < 1")
    end

    it "applies separate evidence without editing the batch" do
      before = File.read(open_batch)
      status, output, = run_cli(
        "verify", open_batch, "--evidence", evidence_file, "jia=jia-B", "yi=yi-B",
      )
      expect(status).to eq(0)
      expect(output["values"]).to eq("jia" => 7, "yi" => 0)
      expect(File.read(open_batch)).to eq(before)
    end

    it "narrows both labels to B when the sealed batch contains the evidence" do
      status, output, = run_cli("possible", sealed_batch)
      expect(status).to eq(0)
      expect(output["jia"].select { |row| row["possible"] }.map { |row| row["observation"] })
        .to eq(["jia-B"])
      expect(output["yi"].select { |row| row["possible"] }.map { |row| row["observation"] })
        .to eq(["yi-B"])
    end

    it "reports the conflicting evidence and signature card pair" do
      before = File.read(card_file)
      status, output, = run_cli("audit", sealed_batch, "--card", card_file)
      expect(status).to eq(1)
      expect(output["base_feasible"]).to be(true)
      expect(output["cards_feasible"]).to be(false)
      expect(output["card_conflict"].map { |row| row["source"] })
        .to contain_exactly("evidence:e1", "signature_card:card-1")
      expect(File.read(card_file)).to eq(before)
    end

    it "keeps normal most_recent reads untouched" do
      store = Prometheus::Client::DataStores::DirectFileStore.new(dir: Dir.mktmpdir)
      metric = store.for_metric(:balance, metric_type: :gauge, metric_settings: { aggregation: :most_recent })
      metric.set(labels: { site: "A" }, val: 12)
      metric.set(labels: { site: "B" }, val: 7)
      expect(metric.all_values).to eq({ { site: "A" } => 12.0, { site: "B" } => 7.0 })
    end
  end
end
