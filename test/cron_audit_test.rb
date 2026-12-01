#
# Specifying fugit
#
# Mon Dec  2 00:00:00 UTC 2026
#


group Fugit::Cron::WindowAudit do

  FALL_BACK_FROM = '2024-11-03 04:00:00 UTC'
  FALL_BACK_TO = '2024-11-03 08:00:00 UTC'

  test 'reports the second 01:30 on the New York fall-back day' do

    plan = {
      'line-a' => {
        cron: '30 1 * * * America/New_York',
        approvals: [ [ '2024-11-03 05:30:00 UTC',
                       '2024-11-03 05:31:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: FALL_BACK_FROM, to: FALL_BACK_TO)

    assert r.ok?, false
    assert r.failures.length, 1

    f = r.failures.first

    assert f[:line], 'line-a'
    assert f[:at], Time.parse('2024-11-03 06:30:00 UTC').to_i
    assert f[:utc], '2024-11-03T06:30:00Z'
    assert f[:local_offset], '-05:00'
    assert f[:local], '2024-11-03T01:30:00-05:00'
    assert f[:reason], :unapproved
    assert f[:approvals], []
    assert f[:bans], []
  end

  test 'approves both 01:30 occurrences when both are approved' do

    plan = {
      'line-a' => {
        cron: '30 1 * * * America/New_York',
        approvals: [
          [ '2024-11-03 05:30:00 UTC', '2024-11-03 05:31:00 UTC' ],
          [ '2024-11-03 06:30:00 UTC', '2024-11-03 06:31:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: FALL_BACK_FROM, to: FALL_BACK_TO)

    assert r.ok?, true
    assert r.failures, []
  end

  test 'reports the first 01:30 and its offset on the fall-back day' do

    plan = {
      'line-a' => {
        cron: '30 1 * * * America/New_York',
        approvals: [ [ '2024-11-03 06:30:00 UTC',
                       '2024-11-03 06:31:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: FALL_BACK_FROM, to: FALL_BACK_TO)

    f = r.failures.first

    assert f[:at], Time.parse('2024-11-03 05:30:00 UTC').to_i
    assert f[:local], '2024-11-03T01:30:00-04:00'
    assert f[:local_offset], '-04:00'
  end

  test 'does not judge two 01:30s by their wall-clock spelling alone' do

    cron = Fugit::Cron.parse('30 1 * * * America/New_York')

    first = Time.parse('2024-11-03 05:30:00 UTC')
    second = Time.parse('2024-11-03 06:30:00 UTC')

    assert cron.match?(first), true
    assert cron.match?(second), true
    assert first.getlocal('-04:00').strftime('%H:%M'), '01:30'
    assert second.getlocal('-05:00').strftime('%H:%M'), '01:30'
  end

  test 'reports a banned Monday for "day 1 OR Monday"' do

    plan = {
      'line-b' => {
        cron: '0 0 1 * mon UTC',
        approvals: [ [ '2024-11-01 00:00:00 UTC',
                       '2024-12-01 00:00:00 UTC' ] ],
        bans: [ [ '2024-11-04 00:00:00 UTC',
                  '2024-11-04 00:01:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2024-11-01 00:00:00 UTC', to: '2024-12-01 00:00:00 UTC')

    assert r.ok?, false
    assert r.failures.length, 1

    f = r.failures.first

    assert f[:line], 'line-b'
    assert f[:utc], '2024-11-04T00:00:00Z'
    assert f[:reason], :banned
    assert f[:approvals].length, 1
    assert f[:bans].length, 1
    assert f[:bans].first[:window],
      '2024-11-04T00:00:00Z..2024-11-04T00:01:00Z'
  end

  test 'treats "day 1 OR Monday" as Fugit does' do

    cron = Fugit::Cron.parse('0 0 1 * mon UTC')

    assert cron.match?(Time.parse('2024-11-01 00:00:00 UTC')), true # a 1st
    assert cron.match?(Time.parse('2024-11-04 00:00:00 UTC')), true # a Mon
    assert cron.match?(Time.parse('2024-11-02 00:00:00 UTC')), false

    assert cron.match?(Time.parse('2024-11-15 00:00:00 UTC')), false
    assert cron.match?(Time.parse('2024-11-30 00:00:00 UTC')), false
  end

  test 'honours the & extension for "day 1 AND Monday"' do

    plan = {
      'line-c' => {
        cron: '0 0 1& * mon UTC',
        approvals: [ [ '2024-01-01 00:00:00 UTC',
                       '2024-04-01 00:00:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2024-01-01 00:00:00 UTC', to: '2024-04-02 00:00:00 UTC')

    assert r.ok?, false

      # only the first Monday that is also the 1st is a trigger, and it is
      # not approved

    assert r.failures.first[:utc], '2024-04-01T00:00:00Z'
  end

  test 'uses half-open intervals at both boundaries' do

    plan = {
      'line-d' => {
        cron: '* * * * * * UTC',
        approvals: [ [ '2025-01-01 00:00:00 UTC',
                       '2025-01-01 00:00:05 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2025-01-01 00:00:00 UTC', to: '2025-01-01 00:00:05 UTC')

    assert r.ok?, true

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2025-01-01 00:00:00 UTC', to: '2025-01-01 00:00:06 UTC')

    assert r.ok?, false
    assert r.failures.first[:utc], '2025-01-01T00:00:05Z'
  end

  test 'reports the earliest actual trigger for each line' do

    plan = {
      'early' => { cron: '0 0 1 * * UTC' },
      'late' => { cron: '* * * * * * UTC' },
      'none' => {
        cron: '* * * * * * UTC',
        approvals: [ [ '2026-01-01 00:00:00 UTC',
                       '2026-01-02 00:00:00 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2026-01-01 00:00:00 UTC', to: '2026-01-02 00:00:00 UTC',
      approvals: [])

    assert r.ok?, false

    f = r.failures
      .sort_by { |ff| ff[:line] }

    assert f.collect { |ff| ff[:line] }, [ 'early', 'late' ]

    assert f.collect { |ff| ff[:utc] },
      [ '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z' ]
  end

  test 'accepts a global approval table' do

    plan = { 'line' => { cron: '* * * * * * UTC' } }

    r = Fugit::Cron::WindowAudit.check(
      plan,
      from: '2026-01-01 00:00:00 UTC',
      to: '2026-01-01 00:00:03 UTC',
      approvals: [ [ '2026-01-01 00:00:00 UTC',
                     '2026-01-01 00:00:03 UTC' ] ])

    assert r.ok?, true
  end

  test 'a ban wins over an approval' do

    plan = {
      'line' => {
        cron: '* * * * * * UTC',
        approvals: [ [ '2026-01-01 00:00:00 UTC',
                       '2026-01-01 00:00:10 UTC' ] ],
        bans: [ [ '2026-01-01 00:00:03 UTC',
                  '2026-01-01 00:00:04 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2026-01-01 00:00:00 UTC', to: '2026-01-01 00:00:10 UTC')

    assert r.ok?, false
    assert r.failures.first[:utc], '2026-01-01T00:00:03Z'
    assert r.failures.first[:reason], :banned
  end

  test 'approval windows may overlap' do

    plan = {
      'line' => {
        cron: '* * * * * * UTC',
        approvals: [
          [ '2026-01-01 00:00:00 UTC', '2026-01-01 00:00:05 UTC' ],
          [ '2026-01-01 00:00:03 UTC', '2026-01-01 00:00:08 UTC' ] ] } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2026-01-01 00:00:00 UTC', to: '2026-01-01 00:00:08 UTC')

    assert r.ok?, true
  end

  test 'does not walk a six-year range second by second' do

    plan = {
      'per-second' => {
        cron: '* * * * * * UTC',
        bans: [
          [ '2025-03-01 06:00:00 UTC', '2025-03-01 06:10:00 UTC' ],
          [ '2027-07-04 12:00:00 UTC', '2027-07-04 12:05:00 UTC' ],
          [ '2029-12-31 23:59:00 UTC', '2030-01-01 00:00:00 UTC' ] ] } }

    from = '2024-01-01 00:00:00 UTC'
    to = '2030-01-01 00:00:00 UTC'

    t0 = monow
    r = Fugit::Cron::WindowAudit.check(
      plan, from: from, to: to,
      approvals: [ [ from, to ] ])
    elapsed = monow - t0

    assert r.ok?, false
    assert r.failures.first[:utc], '2025-03-01T06:00:00Z'
    assert elapsed < 5, true
  end

  test 'checks scattered boundaries in a six-year window' do

    approvals = [
      [ '2024-01-01 00:00:00 UTC', '2024-06-01 00:00:00 UTC' ],
      [ '2024-06-01 00:00:00 UTC', '2025-01-01 00:00:00 UTC' ],
      [ '2025-02-01 00:00:00 UTC', '2026-01-01 00:00:00 UTC' ],
      [ '2026-06-01 00:00:00 UTC', '2030-01-01 00:00:00 UTC' ] ]

    plan = { 'line' => { cron: '* * * * * * UTC', approvals: approvals } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: '2024-01-01 00:00:00 UTC', to: '2030-01-01 00:00:00 UTC')

    assert r.ok?, false
    assert r.failures.first[:utc], '2025-01-01T00:00:00Z'
    assert r.results.length, 1
    assert r.line('line')[:ok], false
  end

  test 'accepts from/to in the plan and lines in many shapes' do

    from = '2026-01-01 00:00:00 UTC'
    to = '2026-01-01 00:00:03 UTC'
    approvals = [ [ from, to ] ]

    forms = [
      { from: from, to: to, approvals: approvals,
        lines: { 'a' => '* * * * * * UTC' } },
      { from: from, to: to, approvals: approvals,
        lines: [ [ 'a', '* * * * * * UTC' ] ] },
      { from: from, to: to, approvals: approvals,
        lines: [ { name: 'a', cron: '* * * * * * UTC' } ] },
      { from: from, to: to, approvals: approvals,
        lines: { 'a' => { cron: '* * * * * * UTC' } } },
      { 'a' => { cron: '* * * * * * UTC' } } ]

    forms.each do |plan|

      r = Fugit::Cron::WindowAudit.check(
        plan, from: from, to: to, approvals: approvals)

      assert r.ok?, true
      assert r.lines.collect { |l| l[:name] }, [ 'a' ]
    end
  end

  test 'accepts positional windows and interval shapes' do

    from = Time.utc(2026, 1, 1)
    to = Time.utc(2026, 1, 1, 0, 0, 3)

    [
      [ from, to ],
      from..to,
      { from: from, to: to },
    ].each do |window|

      r = Fugit::Cron::WindowAudit.check(
        [ '* * * * * * UTC' ],
        window,
        approvals: [ [ from, to ] ])

      assert r.ok?, true
    end

    r = Fugit::Cron::WindowAudit.check(
      { 'a' => { cron: '* * * * * * UTC',
                 approvals: [ { start: from, end: to } ] } },
      from: from, to: to)

    assert r.ok?, true

    r = Fugit::Cron::WindowAudit.check(
      { 'a' => { cron: '* * * * * * UTC', windows: [ [ from, to ] ] } },
      from: from, to: to)

    assert r.ok?, true
  end

  test 'loads plans from JSON text and files' do

    require 'tmpdir'

    json = <<-JSON
    { "from": "2026-01-01 00:00:00 UTC",
      "to": "2026-01-01 00:00:03 UTC",
      "lines": { "a": { "cron": "* * * * * * UTC",
        "approvals": [ [ "2026-01-01 00:00:00 UTC",
                         "2026-01-01 00:00:03 UTC" ] ] } } }
    JSON

    plan = Fugit::Cron::WindowAudit.load(json)

    assert plan.class, Hash
    assert Fugit::Cron::WindowAudit.check(plan).ok?, true

    path = File.join(Dir.tmpdir, "fugit-cron-audit-#{$$}.json")

    begin

      File.write(path, json)
      plan = Fugit::Cron::WindowAudit.load(path)

      assert Fugit::Cron::WindowAudit.check(plan).ok?, true

    ensure

      File.unlink(path) if File.exist?(path)
    end
  end

  test 'fails on plans that cannot be understood' do

    assert_error(
      lambda {
        Fugit::Cron::WindowAudit.check(
          { 'a' => { cron: 'not a cron' } },
          from: '2026-01-01 00:00:00 UTC',
          to: '2026-01-02 00:00:00 UTC') },
      ArgumentError, /^invalid cron/)

    assert_error(
      lambda {
        Fugit::Cron::WindowAudit.check(
          { 'a' => '* * * * * * UTC' },
          from: '2026-01-02 00:00:00 UTC',
          to: '2026-01-01 00:00:00 UTC') },
      ArgumentError, /must not be after/)
  end

  test 'reports failures in a compact report' do

    plan = { 'a' => { cron: '30 1 * * * America/New_York' } }

    r = Fugit::Cron::WindowAudit.check(
      plan, from: FALL_BACK_FROM, to: FALL_BACK_TO)

    assert r.report, /^window 2024-11-03T04:00:00Z\.\.2024-11-03T08:00:00Z$/
    assert r.report, /^a: FAIL 2024-11-03T05:30:00Z \(30 1 \* \* \* America/
    assert r.to_s, /unapproved cron trigger/
  end
end
