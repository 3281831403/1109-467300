# frozen_string_literal: true

require 'spec_helper'

RSpec.describe DBF::Reconciliation::RevisionTracker do
  R = DBF::Reconciliation

  let(:tracker) { described_class.new }
  let(:entry) { R::Entry.build(currency: 'C', product: 'P', amount: 1) }

  def manifest(revision, amount, replaces: nil)
    R::Manifest.build(id: 'X', version: 'v', revision:,
                      entries: [R::Entry.build(currency: 'C', product: 'P', amount:, source: nil)],
                      replaces:)
  end

  describe '#register' do
    it 'applies an origin revision immediately' do
      events = []
      status, = tracker.register(manifest(1, 1)) { |event| events << event }
      expect(status).to eq :applied
      expect(events).to eq [[:apply, manifest(1, 1)]]
      expect(tracker.applied?(['X', 1])).to be true
    end

    it 'parks a replacement whose prerequisite is missing' do
      status, blocked = tracker.register(manifest(2, 2, replaces: ['X', 1])) { }
      expect(status).to eq :pending
      expect(blocked).to eq [['X', 1]]
      expect(tracker.applied?(['X', 2])).to be false
    end

    it 'treats identical content as a duplicate' do
      tracker.register(manifest(1, 1)) { }
      status, = tracker.register(manifest(1, 1)) { }
      expect(status).to eq :duplicate
    end

    it 'flags different content for the same revision as a conflict' do
      tracker.register(manifest(1, 1)) { }
      status, = tracker.register(manifest(1, 2)) { }
      expect(status).to eq :conflict
      expect(tracker.conflicted?(['X', 1])).to be true
    end
  end

  describe '#sign_off' do
    it 'raises when there is no conflict for the revision' do
      expect { tracker.sign_off('X', 1, manifest(1, 1)) { } }
        .to raise_error(ArgumentError, /no conflict/)
    end

    it 'raises when the chosen manifest is not one of the candidates' do
      tracker.register(manifest(1, 1)) { }
      tracker.register(manifest(1, 2)) { }
      foreign = R::Manifest.build(id: 'Z', version: 'v', revision: 9, entries: [entry])
      expect { tracker.sign_off('X', 1, foreign) { } }
        .to raise_error(ArgumentError, /not one of the conflicting candidates/)
    end

    it 'replaces an already applied revision and drains its waiters' do
      original = manifest(1, 1)
      correction = manifest(1, 2)
      follow_up = manifest(2, 3, replaces: ['X', 1])
      tracker.register(original) { }
      tracker.register(correction) { }
      tracker.register(follow_up) { }

      events = []
      status, = tracker.sign_off('X', 1, correction) { |event| events << event }
      expect(status).to eq :applied
      expect(events.map(&:first)).to eq [:replace, :replace]
      expect(events[0][1]).to eq original
      expect(tracker.applied?(['X', 2])).to be true
    end

    it 'admits a signed-off revision that was still waiting on its chain' do
      # Two competing revisions arrive before the origin they replace.
      first = manifest(2, 2, replaces: ['X', 1])
      second = manifest(2, 9, replaces: ['X', 1])
      tracker.register(first) { }
      tracker.register(second) { }
      expect(tracker.conflicted?(['X', 2])).to be true

      status, blocked = tracker.sign_off('X', 2, second) { }
      expect(status).to eq :pending
      expect(blocked).to eq [['X', 1]]
      expect(tracker.manifest(['X', 2])).to eq second
    end
  end

  describe '#candidates and #pending_manifests' do
    it 'lists each distinct content payload once' do
      original = manifest(1, 1)
      other = manifest(1, 2)
      tracker.register(original) { }
      tracker.register(other) { }
      expect(tracker.candidates(['X', 1]).map { |candidate| candidate.entries.first.amount })
        .to contain_exactly(Rational(1), Rational(2))
    end

    it 'exposes manifests that have not posted' do
      tracker.register(manifest(2, 2, replaces: ['X', 1])) { }
      expect(tracker.pending_manifests.map(&:key)).to eq [['X', 2]]
    end
  end
end
