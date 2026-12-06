#
# Specifying fugit
#

group Fugit::WorkOrder do

  test 'applies calendar months and days before walk seconds' do

    w = Fugit::WorkOrder.new(
      id: 'T1',
      zone: 'Europe/Berlin',
      start: '2025-02-28 12:00',
      calendar: '1M2d',
      walk_seconds: 3600,
      downtimes: [ [ '12:30', '13:30' ] ])

    t = w.intermediate_times.first

    assert t.strftime('%F %T %z'), '2025-03-30 12:00:00 +0200'

    c = w.candidates.first

    assert c.strftime('%F %T %z'), '2025-03-30 14:00:00 +0200'
  end

  test 'clamps calendar months to the end of the target month' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin', start: '2025-01-31 12:00', calendar: '1M')

    assert w.intermediate_times.first.strftime('%F %T'),
      '2025-02-28 12:00:00'

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin', start: '2024-01-31 12:00', calendar: '1M')

    assert w.intermediate_times.first.strftime('%F %T'),
      '2024-02-29 12:00:00'
  end

  test 'keeps both repeated-hour landings' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin', start: '2025-09-26 02:30', calendar: '1M')

    assert w.intermediate_times.size, 2

    assert w.intermediate_times.map { |t| t.utc.strftime('%F %T') },
      [ '2025-10-26 00:30:00', '2025-10-26 01:30:00' ]
  end

  test 'reports no landing for a skipped time' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin', start: '2025-02-28 02:30', calendar: '1M2d')

    assert_empty w.intermediate_times
    assert w.landing_missing?
  end

  test 'uses specified landing occurrence' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin',
      start: '2025-09-26 02:30',
      calendar: '1M',
      landing_occurrence: :second)

    assert w.intermediate_times.map { |t| t.utc.strftime('%F %T') },
      [ '2025-10-26 01:30:00' ]
  end

  test 'skips an overlapping downtime only once' do

    a = Fugit::Downtime.new(
      '12:00', '13:00', zone: 'Europe/Berlin', date: '2025-03-30')
    b = Fugit::Downtime.new(
      '12:30', '14:00', zone: 'Europe/Berlin', date: '2025-03-30')

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin',
      start: '2025-03-30 11:00',
      walk_seconds: 2 * 3600,
      downtimes: [ a, b ])

    assert w.candidates.first.strftime('%F %T'), '2025-03-30 15:00:00'
  end

  test 'keeps skipping the next downtime after an extension' do

    a = Fugit::Downtime.new(
      '12:00', '13:00', zone: 'Europe/Berlin', date: '2025-03-30')
    c = Fugit::Downtime.new(
      '14:00', '15:00', zone: 'Europe/Berlin', date: '2025-03-30')

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin',
      start: '2025-03-30 11:00',
      walk_seconds: 3 * 3600,
      downtimes: [ a, c ])

    assert w.candidates.first.strftime('%F %T'), '2025-03-30 16:00:00'
  end

  test 'yields both candidates without a signed due' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ [ '02:15', '02:45' ] ])

    assert w.candidates.map { |t| t.utc.strftime('%F %T') },
      [ '2025-10-26 01:00:00', '2025-10-26 01:30:00' ]
  end

  test 'a signed local due selects the first fall-back occurrence' do

    w = Fugit::WorkOrder.new(
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ [ '02:15', '02:45' ] ],
      expected_due: '2025-10-26 02:30')

    assert w.matching_candidates.map { |t| t.utc.strftime('%F %T') },
      [ '2025-10-26 01:30:00' ]

    assert w.deterministic_due.utc.strftime('%F %T'),
      '2025-10-26 01:30:00'
  end
end

group Fugit::Batch do

  test 'reports each ticket candidates and the shared downtime occurrences' do

    d = Fugit::Downtime.new(
      '02:15', '02:45',
      zone: 'Europe/Berlin', date: '2025-10-26', seconds: 1800, id: 'D1')

    t1 = Fugit::WorkOrder.new(
      id: 'T1',
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ 'D1' ])
    t2 = Fugit::WorkOrder.new(
      id: 'T2',
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ 'D1' ],
      expected_due: '2025-10-26 02:30')

    b = Fugit::Batch.new(
      zone: 'Europe/Berlin', downtimes: [ d ], tickets: [ t1, t2 ])

    assert b.consistent?

    r = b.to_h[:tickets]

    assert r[0][:candidates],
      [ '2025-10-26 01:00:00 UTC', '2025-10-26 01:30:00 UTC' ]
    assert_nil r[0][:deterministic_due]
    assert r[1][:deterministic_due], '2025-10-26 01:30:00 UTC'
    assert r[1][:supported]['D1'], [ :first ]
  end

  test 'marks the tickets that make a shared interpretation impossible' do

    d = Fugit::Downtime.new(
      '02:15', '02:45',
      zone: 'Europe/Berlin', date: '2025-10-26', seconds: 1800, id: 'D1')

    t1 = Fugit::WorkOrder.new(
      id: 'T1',
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ 'D1' ],
      expected_due: '2025-10-26 02:30')
    t2 = Fugit::WorkOrder.new(
      id: 'T2',
      zone: 'Europe/Berlin',
      start: '2025-10-26 00:00 UTC',
      walk_seconds: 60 * 60,
      downtimes: [ 'D1' ],
      expected_due: '2025-10-26 02:45')

    b = Fugit::Batch.new(
      zone: 'Europe/Berlin', downtimes: [ d ], tickets: [ t1, t2 ])

    assert_false b.consistent?

    c = b.conflicts.find { |cc| cc[:type] == :conflicting_tickets }

    assert c[:tickets], [ 'T1', 'T2' ]
  end
end
