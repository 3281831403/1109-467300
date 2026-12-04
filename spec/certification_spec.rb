require_relative 'spec_helper'

describe RDF::Certification do
  let(:north) { RDF::URI('http://gsb.example/north') }
  let(:south) { RDF::URI('http://gsb.example/south') }
  let(:ds) { RDF::URI('http://gsb.example/dS') }
  let(:dp) { RDF::URI('http://gsb.example/dP') }
  let(:do_uri) { RDF::URI('http://gsb.example/dO') }
  let(:d) { RDF::Statement.new(ds, dp, do_uri) }
  let(:s0) { RDF::URI('http://gsb.example/s0') }
  let(:p0) { RDF::URI('http://gsb.example/p0') }
  let(:s1) { RDF::URI('http://gsb.example/s1') }
  let(:p1) { RDF::URI('http://gsb.example/p1') }
  let(:middle) { RDF::Statement.new(s1, p1, d, tripleTerm: true) }
  let(:outer) { RDF::Statement.new(s0, p0, middle, graph_name: north) }
  let(:north_d) { RDF::Statement.new(ds, dp, do_uri, graph_name: north) }
  let(:south_d) { RDF::Statement.new(ds, dp, do_uri, graph_name: south) }
  let(:outer_as_target) do
    RDF::Statement.new(s0, p0, RDF::Statement.new(s1, p1, d, tripleTerm: true))
  end

  let(:repository) { RDF::Repository.new }
  let(:cert) { repository.certification(signing_key: 'test-key') }

  describe 'the repository port' do
    it 'exposes a registry under several conventional names' do
      expect(repository.certification).to be_a(RDF::Certification::Registry)
      expect(repository.certifier).to eq(repository.certification)
      expect(repository.auditor).to eq(repository.certification)
      expect(RDF::Repository::Certification).to eq(RDF::Certification::Registry)
      expect(RDF::Certification::Certifier).to eq(RDF::Certification::Registry)
    end

    it 'can be constructed standalone and via RDF::Certification.new' do
      registry = RDF::Certification::Registry.new
      expect(registry.repository).to be_a(RDF::Repository)
      expect(RDF::Certification.new).to be_a(RDF::Certification::Registry)
      registry_with_repo = RDF::Certification::Registry.new(repository: repository)
      expect(registry_with_repo.repository).to eq(repository)
    end
  end

  describe 'three-way classification and graph isolation' do
    before do
      cert.ingest(outer, occurrence: 'outer-1')
      cert.ingest(south_d, occurrence: 'south-d-1')
    end

    it 'classifies the north D as a depth-2 mention attributed to outer-1' do
      verdict = cert.certify(north, d)
      expect(verdict).to be_a(RDF::Certification::Verdict)
      expect(verdict.status).to eq(:mentioned)
      expect(verdict.state).to eq(:mentioned)
      expect(verdict).to be_mentioned
      expect(verdict).to eq(:mentioned)
      expect(verdict.to_s).to eq('mentioned')

      expect(verdict.mentions.size).to eq(1)
      mention = verdict.mentions.first
      expect(mention).to be_a(RDF::Certification::Evidence)
      expect(mention.kind).to eq(:mention)
      expect(mention.outer_occurrence_id).to eq('outer-1')
      expect(mention.occurrence_id).to eq('outer-1')
      expect(mention.depth).to eq(2)
      expect(mention.object_layers).to eq(2)
      expect(mention.layer).to eq(2)
      expect(mention.path).to eq([:object, :object])
      expect(mention.layer_path).to eq([1, 2])
      expect(mention.chain.size).to eq(3)
    end

    it 'does not let a direct south declaration upgrade the north mention' do
      expect(cert.status(north, d)).to eq(:mentioned)
      expect(cert.mentioned?(north, d)).to be true

      south_verdict = cert.certify(south, d)
      expect(south_verdict.status).to eq(:stated)
      expect(south_verdict.stated_occurrence_ids).to eq(['south-d-1'])
      expect(cert.stated?(south, d)).to be true
    end

    it 'keeps the default graph separate from every named graph' do
      expect(cert.certify(nil, d).status).to eq(:absent)
      expect(cert.certify(false, d).status).to eq(:absent)
      expect(cert.absent?(nil, d)).to be true
      expect(cert.status(nil, d)).to eq(:absent)
    end

    it 'treats the outer statement itself as a top-level north declaration' do
      verdict = cert.certify(north, outer_as_target)
      expect(verdict.status).to eq(:stated)
      expect(verdict.stated_occurrence_ids).to eq(['outer-1'])
      expect(verdict.direct_evidences.first.depth).to eq(0)
      expect(verdict.direct_evidences.first.path).to eq([])
    end

    it 'keeps nested triples as native statement objects instead of reification' do
      stored_outer = repository.each_statement.find { |statement| statement.subject == s0 }
      expect(stored_outer.object).to be_a(RDF::Statement)
      expect(stored_outer.object.object).to be_a(RDF::Statement)
      reified = 0
      repository.each_statement.each do |statement|
        reified += 1 if statement.predicate == RDF.type && statement.object == RDF[:Statement]
      end
      expect(reified).to eq(0)
    end
  end

  describe 'per-occurrence ledger and signed revocation tickets' do
    before do
      cert.ingest(outer, occurrence: 'outer-1')
      cert.ingest(south_d, occurrence: 'south-d-1')
      cert.ingest(north_d, occurrence: 'north-d-1')
      cert.ingest(north_d.dup, occurrence: 'north-d-2')
    end

    it 'tracks duplicate content as two occurrences while the repository stores one quad' do
      expect(cert.occurrences.map(&:id)).to eq(%w[outer-1 south-d-1 north-d-1 north-d-2])
      expect(repository.query([ds, dp, do_uri, north]).to_a.size).to eq(1)
      verdict = cert.certify(north, d)
      expect(verdict.status).to eq(:stated)
      expect(verdict.stated_occurrence_ids).to eq(%w[north-d-1 north-d-2])
      expect(verdict.occurrence_ids).to contain_exactly(
        'outer-1', 'north-d-1', 'north-d-2'
      )
    end

    it 'revokes one ticket-named occurrence and still confirms D via the other' do
      earlier = cert.certify(north, d)
      ticket = cert.issue_ticket('north-d-1')
      expect(ticket).to be_a(RDF::Certification::Ticket)
      expect(ticket).to be_signed
      expect(ticket.valid?('test-key')).to be true
      expect(ticket.verify('test-key')).to be true

      correction = cert.apply_ticket(ticket)
      expect(correction).to be_a(RDF::Certification::Correction)
      expect(correction.occurrence.id).to eq('north-d-1')
      expect(correction.affected_graphs).to contain_exactly(north)
      expect(correction.verdicts.map(&:status)).to eq([:stated])
      expect(cert.occurrence('north-d-1').revoked?).to be true
      expect(cert.occurrence('north-d-2').active?).to be true

      current = cert.certify(north, d)
      expect(current.status).to eq(:stated)
      expect(current.stated_occurrence_ids).to eq(['north-d-2'])

      expect(earlier.status).to eq(:stated)
      expect(earlier.stated_occurrence_ids).to eq(%w[north-d-1 north-d-2])
      expect(cert.history).to include(earlier)
    end

    it 'returns to depth-2 mention only after the second D occurrence is revoked' do
      cert.apply_ticket(cert.issue_ticket('north-d-1'))
      cert.apply_ticket(cert.issue_ticket('north-d-2'))

      final = cert.certify(north, d)
      expect(final.status).to eq(:mentioned)
      expect(final.stated_occurrence_ids).to be_empty
      expect(final.mentions.size).to eq(1)
      mention = final.mentions.first
      expect(mention.outer_occurrence_id).to eq('outer-1')
      expect(mention.depth).to eq(2)

      expect(cert.status(north, outer_as_target)).to eq(:stated)
      expect(cert.certify(north, outer_as_target).stated_occurrence_ids).to eq(['outer-1'])

      expect(cert.status(south, d)).to eq(:stated)
      expect(cert.status(nil, d)).to eq(:absent)
    end

    it 'allows the same ticket to be applied exactly once' do
      ticket = cert.issue_ticket('north-d-1')
      first = cert.apply_ticket(ticket)
      second = cert.apply_ticket(ticket)
      expect(second).to equal(first)
      expect(ticket.applied?).to be true
      expect(cert.corrections.size).to eq(1)
      expect(cert.occurrence('north-d-1').revoked?).to be true
    end

    it 'rejects a ticket with an invalid signature without revoking anything' do
      bad = RDF::Certification::Ticket.sign('north-d-1', key: 'a-different-key')
      expect { cert.apply_ticket(bad) }.to raise_error(RDF::Certification::InvalidTicketError)
      expect(cert.occurrence('north-d-1').revoked?).to be false
      expect(cert.status(north, d)).to eq(:stated)
    end

    it 'accepts a ticket hash or a bare occurrence keyword as a correction' do
      correction = cert.apply_ticket({ occurrence_id: 'north-d-1' })
      expect(correction.occurrence.id).to eq('north-d-1')
      expect(cert.status(north, d)).to eq(:stated)

      correction2 = cert.apply_ticket(occurrence_id: 'north-d-2')
      expect(correction2.occurrence.id).to eq('north-d-2')
      expect(cert.status(north, d)).to eq(:mentioned)
    end

    it 're-checks only the chains and graphs affected by a ticket' do
      south_verdict = cert.certify(south, d)
      north_before = cert.certify(north, d)
      correction = cert.apply_ticket(cert.issue_ticket('north-d-1'))

      expect(correction.affected_keys.size).to eq(1)
      expect(correction.affected_keys.first.first).to eq(north)
      expect(correction.removed_evidences.map(&:kind)).to eq([:direct])
      expect(cert.history).to include(south_verdict)
      expect(cert.history).to include(north_before)
      expect(cert.status(south, d)).to eq(:stated)
      expect(cert.status(north, d)).to eq(:stated)
    end

    it 'keeps prior certification results viewable through the history API' do
      first = cert.certify(north, d)
      cert.apply_ticket(cert.issue_ticket('north-d-1'))
      second = cert.certify(north, d)
      cert.apply_ticket(cert.issue_ticket('north-d-2'))
      third = cert.certify(north, d)

      expect(first.status).to eq(:stated)
      expect(first.stated_occurrence_ids).to eq(%w[north-d-1 north-d-2])
      expect(second.status).to eq(:stated)
      expect(second.stated_occurrence_ids).to eq(['north-d-2'])
      expect(third.status).to eq(:mentioned)

      history = cert.certification_history
      expect(history).to include(first, second, third)
      expect(cert.certificates).to eq(history)
    end
  end

  describe 'native RDF reading of the local small volume' do
    it 'reads the N-Quads fixture and reproduces the whole scenario' do
      occurrences = cert.read_file(fixture_path('certification_north_south.nq'),
                                   format: :nquads, rdfstar: true)
      expect(occurrences.size).to eq(5)
      expect(repository.count).to eq(4)

      north_verdict = cert.certify(north, d)
      expect(north_verdict.status).to eq(:stated)
      expect(north_verdict.stated_occurrence_ids.size).to eq(2)
      mention = north_verdict.mentions.first
      expect(mention.depth).to eq(2)
      expect(mention.outer_occurrence_id).to eq(occurrences.first.id)
      expect(occurrences.first.statement.graph_name).to eq(north)

      expect(cert.status(south, d)).to eq(:stated)
      expect(cert.status(nil, d)).to eq(:absent)
      expect(cert.status(north, outer_as_target)).to eq(:stated)
    end

    it 'reads RDF text through read_text with RDF-star enabled' do
      text = File.read(fixture_path('certification_north_south.nq'))
      registry = RDF::Certification::Registry.new
      occurrences = registry.read_text(text)
      expect(occurrences.size).to eq(5)
      expect(registry.status(north, d)).to eq(:stated)
      expect(registry.status(south, d)).to eq(:stated)
      expect(registry.status(nil, d)).to eq(:absent)
      expect(registry.certify(north, d).mentions.first.depth).to eq(2)
    end

    it 'parses a double-nested triple term constructed as original RDF objects' do
      text = <<~NQ
        <http://gsb.example/s0> <http://gsb.example/p0> <<( <http://gsb.example/s1> <http://gsb.example/p1> <<( <http://gsb.example/dS> <http://gsb.example/dP> <http://gsb.example/dO> )>> )>> <http://gsb.example/north> .
      NQ
      registry = RDF::Certification::Registry.new
      registry.read_text(text)
      verdict = registry.certify(north, d)
      expect(verdict.status).to eq(:mentioned)
      expect(verdict.mentions.first.depth).to eq(2)
      expect(verdict.mentions.first.chain.map(&:class)).to all(eq(RDF::Statement))
    end
  end

  describe 'automatic occurrence tracking from ordinary repository writes' do
    it 'records one occurrence per write even when content deduplicates' do
      repo = RDF::Repository.new
      registry = repo.certification
      repo << north_d
      repo << north_d

      expect(registry.occurrences.size).to eq(2)
      expect(repo.count).to eq(1)
      expect(registry.status(north, d)).to eq(:stated)

      registry.revoke_occurrence(registry.occurrences.first.id)
      expect(registry.status(north, d)).to eq(:stated)

      registry.revoke_occurrence(registry.occurrences.last.id)
      expect(registry.status(north, d)).to eq(:absent)
    end

    it 'does not double-record writes performed through ingest' do
      cert.ingest(north_d, occurrence: 'explicit-1')
      expect(cert.occurrences.size).to eq(1)
      expect(cert.occurrence('explicit-1')).not_to be_nil
    end

    it 'syncs statements already stored before the port was attached' do
      preloaded = RDF::Repository.new
      preloaded.insert(outer)
      preloaded.insert(south_d)
      registry = RDF::Certification::Registry.new(preloaded)

      expect(registry.occurrences.size).to eq(2)
      expect(registry.status(north, d)).to eq(:mentioned)
      expect(registry.certify(north, d).mentions.first.depth).to eq(2)
      expect(registry.status(south, d)).to eq(:stated)

      preloaded << north_d
      expect(registry.occurrences.size).to eq(3)
      expect(registry.status(north, d)).to eq(:stated)
    end
  end

  describe 'calling conventions and cross-entry points' do
    it 'accepts keyword arguments, array triples and repository delegates' do
      cert.ingest([ds, dp, do_uri, north], occurrence: 'quad-array-1')

      expect(cert.certify(graph: north, triple: [ds, dp, do_uri]).status).to eq(:stated)
      expect(cert.certify(north, [ds, dp, do_uri]).status).to eq(:stated)
      expect(repository.certify(north, d).status).to eq(:stated)
      expect(repository.audit(north, d).status).to eq(:stated)
      expect(RDF::Certification.certify(repository, north, d).status).to eq(:stated)
      expect(repository.receive_quad(north_d, 'delegate-occ').id).to eq('delegate-occ')
    end

    it 'matches symbol and string graph names against URI graph names' do
      cert.ingest(RDF::Statement.new(ds, dp, do_uri, graph_name: :north), occurrence: 'sym-1')
      expect(cert.status('north', d)).to eq(:stated)
      expect(cert.status(:north, d)).to eq(:stated)
      expect(cert.certify(RDF::URI('north'), d).status).to eq(:stated)
    end

    it 'supports positional occurrence numbers and constructor signing' do
      occurrence = cert.ingest(north_d, 'positional-id')
      expect(occurrence.id).to eq('positional-id')

      ticket = RDF::Certification::Ticket.new('positional-id', key: 'test-key')
      expect(ticket).to be_signed
      correction = cert.apply_ticket(ticket)
      expect(correction.occurrence.id).to eq('positional-id')
    end

    it 'raises on duplicate occurrence numbers' do
      cert.ingest(north_d, occurrence: 'dup-id')
      expect { cert.ingest(north_d, occurrence: 'dup-id') }.to raise_error(
        RDF::Certification::DuplicateOccurrenceError
      )
    end

    it 'raises when certifying without a triple' do
      expect { cert.certify(north) }.to raise_error(ArgumentError)
    end

    it 'accepts a single quad carrying its graph name' do
      cert.ingest(south_d, occurrence: 'one-arg-1')
      verdict = cert.certify(south_d)
      expect(verdict.status).to eq(:stated)
      expect(verdict.graph_name).to eq(south)
    end

    it 'supports ticket self-application and alternative ticket names' do
      cert.ingest(north_d, occurrence: 'self-apply-1')
      ticket = RDF::Certification::CertificationTicket.sign('self-apply-1', key: 'test-key')
      correction = ticket.apply(cert)
      expect(correction).to be_a(RDF::Certification::Correction)
      expect(cert.status(north, d)).to eq(:absent)
    end
  end
end
