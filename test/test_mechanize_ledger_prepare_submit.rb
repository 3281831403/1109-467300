# frozen_string_literal: true

require 'minitest/autorun'
require 'mechanize'
require 'mechanize/ledger/in_process'

class TestMechanizeLedgerPrepareSubmit < Minitest::Test
  BASE_REG = Mechanize::Ledger::DoubleNetwork::REGISTRATION_BASE
  BASE_VAL = Mechanize::Ledger::DoubleNetwork::VALIDATION_BASE
  NORMAL = Mechanize::Ledger::FixtureForm::NORMAL_BUTTON_VALUE
  UTF8_ONLY = Mechanize::Ledger::FixtureForm::UTF8_ONLY_BUTTON_VALUE
  EXPECTED_WIN_BODY = '%89%B7%93x=21&%89%B7%93x=22&commit=%95%81%92%CA'
  EXPECTED_UTF8_BODY = '%E6%B8%A9%E5%BA%A6=21&%E6%B8%A9%E5%BA%A6=22&commit=%E2%98%83'

  def setup
    @networks = []
    @agent = Mechanize.new
    @client = Mechanize::Ledger::Client.new(@agent)
  end

  def teardown
    @networks.each(&:shutdown)
  end

  def harness(**options)
    network = Mechanize::Ledger::DoubleNetwork.new(**options)
    @networks << network
    page = @agent.get(Mechanize::Ledger::DoubleNetwork::FIXTURE_URL)
    form = page.forms.first
    normal = form.button_with(value: NORMAL)
    special = form.button_with(value: UTF8_ONLY)
    [network, form, normal, special]
  end

  def prepare_normal(network, form, normal, **build_options)
    prepared = @client.build_prepared(
      form, normal,
      registration: BASE_REG,
      validation: BASE_VAL,
      **build_options
    )
    @client.prepare(prepared, validation_base: BASE_VAL)
    prepared
  end

  def post_record(network, suffix)
    network.registration.recorder.records.reverse.find do |record|
      record.method == 'POST' && record.target.end_with?(suffix)
    end
  end

  def test_fixture_keeps_duplicate_temperature_controls_and_disabled_snowman
    _network, form, normal, special = harness

    assert_equal [['温度', '21'], ['温度', '22'], ['frozen_snowman', '☃']],
                 form.fields.map { |field| [field.name, field.value] }

    disabled = form.field_with(name: 'frozen_snowman')
    assert_equal '☃', disabled.value
    assert_equal 'disabled', disabled.node['disabled']

    assert_equal [NORMAL, UTF8_ONLY], form.submits.map(&:value)
    assert_nil normal.node['formaction']
    assert_equal "#{BASE_REG}/ledger/register-utf8", special.node['formaction']

    form.reset
    form.add_button_to_query(normal)
    normal_pairs = form.successful_controls.flat_map { |control| control.query_value }
    assert_equal [['温度', '21'], ['温度', '22'], ['commit', NORMAL]], normal_pairs
    refute(normal_pairs.any? { |name, value| name == 'frozen_snowman' || value == '☃' && name != 'commit' })

    form.reset
    form.add_button_to_query(special)
    special_pairs = form.successful_controls.flat_map { |control| control.query_value }
    assert_equal [['温度', '21'], ['温度', '22'], ['commit', UTF8_ONLY]], special_pairs
  end

  def test_negotiator_follows_registration_priority_and_round_trip
    controls_normal = [
      Mechanize::Ledger::Control.new(name: '温度', value: '21', source: 'field', order: 1),
      Mechanize::Ledger::Control.new(name: '温度', value: '22', source: 'field', order: 2),
      Mechanize::Ledger::Control.new(name: 'commit', value: NORMAL, source: 'submit_button', order: 3)
    ]
    controls_special = controls_normal.map(&:dup)
    controls_special.last.value = UTF8_ONLY

    registration = Mechanize::Ledger::Capabilities.new(
      desk: 'registration', generation: 1,
      charsets: %w[Windows-31J UTF-8], max_body_bytes: 16_384
    )
    validation = Mechanize::Ledger::Capabilities.new(
      desk: 'validation', generation: 1,
      charsets: %w[Windows-31J UTF-8], max_body_bytes: 16_384
    )

    decision = Mechanize::Ledger::Negotiator.choose(controls_normal, registration, validation)
    assert decision.success?
    assert_equal 'Windows-31J', decision.chosen_token

    decision_special = Mechanize::Ledger::Negotiator.choose(controls_special, registration, validation)
    assert_equal 'UTF-8', decision_special.chosen_token

    cp932_reg = Mechanize::Ledger::Capabilities.new(
      desk: 'registration', generation: 1,
      charsets: %w[CP932 UTF8], max_body_bytes: 16_384
    )
    decision_alias = Mechanize::Ledger::Negotiator.choose(controls_normal, cp932_reg, validation)
    assert_equal 'Windows-31J', decision_alias.chosen_token
  end

  def test_disjoint_approved_charsets_report_approval_blockers
    controls = [Mechanize::Ledger::Control.new(name: '温度', value: '21', source: 'field', order: 1)]
    registration = Mechanize::Ledger::Capabilities.new(
      desk: 'registration', generation: 1, charsets: %w[Windows-31J], max_body_bytes: 1024
    )
    validation = Mechanize::Ledger::Capabilities.new(
      desk: 'validation', generation: 1, charsets: %w[UTF-8], max_body_bytes: 1024
    )

    decision = Mechanize::Ledger::Negotiator.choose(controls, registration, validation)
    refute decision.success?
    approval_blockers = decision.diagnosis.select { |blocker| blocker[:kind] == :approval }
    assert approval_blockers.any? do |blocker|
      blocker[:desk] == 'validation' && blocker[:charset] == 'Windows-31J'
    end
    assert_includes decision.diagnosis_text, 'validation'
    assert_raises(Mechanize::Ledger::NegotiationConflict) do
      raise Mechanize::Ledger::NegotiationConflict.new(decision)
    end

    reverse_registration = Mechanize::Ledger::Capabilities.new(
      desk: 'registration', generation: 1, charsets: %w[UTF-8], max_body_bytes: 1024
    )
    reverse_validation = Mechanize::Ledger::Capabilities.new(
      desk: 'validation', generation: 1, charsets: %w[Windows-31J], max_body_bytes: 1024
    )
    reverse_decision = Mechanize::Ledger::Negotiator.choose(controls, reverse_registration, reverse_validation)
    refute reverse_decision.success?
    assert reverse_decision.diagnosis.any? do |blocker|
      blocker[:kind] == :approval && blocker[:desk] == 'validation' && blocker[:charset] == 'UTF-8'
    end
  end

  def test_wire_codec_reads_bytes_per_announced_charset
    pairs = [['温度', '21'], ['温度', '22'], ['commit', NORMAL]]
    assert_equal pairs, Mechanize::Ledger::WireCodec.read_pairs(EXPECTED_WIN_BODY, 'Windows-31J')

    utf8_pairs = [['温度', '21'], ['温度', '22'], ['commit', UTF8_ONLY]]
    assert_equal utf8_pairs, Mechanize::Ledger::WireCodec.read_pairs(EXPECTED_UTF8_BODY, 'UTF-8')

    rebuilt = Mechanize::Ledger::WireCodec.build_body(pairs, 'Windows-31J')
    assert_equal EXPECTED_WIN_BODY, rebuilt
  end

  def test_normal_button_uses_windows31j_and_both_desks_record_identical_body
    network, form, normal, _special = harness
    prepared = @client.build_prepared(
      form, normal, registration: BASE_REG, validation: BASE_VAL
    )

    assert_equal 'Windows-31J', prepared.encoding
    assert_equal EXPECTED_WIN_BODY, prepared.body
    assert_equal [['温度', '21'], ['温度', '22'], ['commit', NORMAL]], prepared.pairs

    ticket = @client.prepare(prepared, validation_base: BASE_VAL)
    payload = @client.submit(prepared, registration_base: BASE_REG)

    assert_equal 'issued', ticket.status
    assert_equal 'ITEM-0001', payload['item']['id']
    refute payload['duplicate']

    prepare_record = network.validation.recorder.records.find do |record|
      record.method == 'POST' && record.target.end_with?('/ledger/prepare')
    end
    submit_record = post_record(network, '/ledger/submit')

    assert_equal prepared.body, prepare_record.raw_body
    assert_equal prepared.body, submit_record.raw_body
    assert_equal prepare_record.raw_body, submit_record.raw_body
    assert_equal prepared.pairs, prepare_record.fields
    assert_equal prepared.pairs, submit_record.fields
    assert_equal 1, prepare_record.generation
    assert_equal 1, submit_record.generation
    assert_equal ticket.id, submit_record.ticket_id
    assert_equal 1, network.registration.items.size
    assert_empty network.validation.items
    refute_includes prepared.body, 'frozen_snowman'
  end

  def test_other_button_forces_utf8_and_both_desks_see_original_bytes
    network, form, _normal, special = harness
    prepared = @client.build_prepared(
      form, special, registration: BASE_REG, validation: BASE_VAL
    )

    assert_equal 'UTF-8', prepared.encoding
    assert_equal EXPECTED_UTF8_BODY, prepared.body

    @client.prepare(prepared, validation_base: BASE_VAL)
    payload = @client.submit(prepared, registration_base: BASE_REG)

    assert_equal true, payload['ok']
    prepare_record = network.validation.recorder.records.find do |record|
      record.method == 'POST' && record.target.end_with?('/ledger/prepare')
    end
    submit_record = post_record(network, '/ledger/register-utf8')

    assert_equal EXPECTED_UTF8_BODY, prepare_record.raw_body
    assert_equal EXPECTED_UTF8_BODY, submit_record.raw_body
    assert_equal [['温度', '21'], ['温度', '22'], ['commit', UTF8_ONLY]], submit_record.fields
    assert_match %r{/ledger/register-utf8\z}, submit_record.target
    assert_equal '☃', submit_record.fields.last.last
  end

  def test_generation_change_voids_ticket_reprepares_and_resend_is_idempotent
    network, form, normal, _special = harness

    prepared = @client.build_prepared(
      form, normal, registration: BASE_REG, validation: BASE_VAL
    )
    @client.prepare(prepared, validation_base: BASE_VAL)
    old_ticket_id = prepared.ticket.id
    old_body = prepared.body.dup

    network.registration.change_generation!(generation: 2, charsets: ['Windows-31J'])
    network.validation.change_generation!(generation: 2, charsets: ['Windows-31J'])

    error = assert_raises(Mechanize::Ledger::TicketRejected) do
      @client.submit(prepared, registration_base: BASE_REG)
    end
    assert_equal 409, error.status
    assert error.stale_generation?
    assert_equal 'ticket_superseded', error.payload['error']

    rejected = network.registration.recorder.records.reverse.find do |record|
      record.ticket_id == old_ticket_id && record.method == 'POST'
    end
    assert_equal 409, rejected.status
    assert_equal old_body, rejected.raw_body
    assert_equal old_body.bytesize, rejected.raw_body.bytesize
    assert_equal 0, network.registration.items.size

    prepared.invalidate_ticket!
    assert_nil prepared.ticket

    fresh = @client.build_prepared(
      form, normal, registration: BASE_REG, validation: BASE_VAL
    )
    assert_equal 2, fresh.registration_caps.generation
    assert_equal ['Windows-31J'], fresh.registration_caps.charsets
    assert_equal 'Windows-31J', fresh.encoding
    assert_equal old_body, fresh.body

    @client.prepare(fresh, validation_base: BASE_VAL)
    assert_equal 2, network.validation.recorder.records.last.generation

    first = @client.submit(fresh, registration_base: BASE_REG)
    refute first['duplicate']
    item_id = first['item']['id']
    assert_equal 1, network.registration.items.size

    second = @client.submit(fresh, registration_base: BASE_REG)
    assert_equal true, second['duplicate']
    assert_equal item_id, second['item']['id']
    assert_equal 1, network.registration.items.size

    successful_submits = network.registration.recorder.records.select do |record|
      record.method == 'POST' && record.target.end_with?('/ledger/submit') &&
        [200, 201].include?(record.status)
    end
    assert_equal 2, successful_submits.size
    assert successful_submits.all? { |record| record.raw_body == fresh.body }
    assert successful_submits.all? { |record| record.generation == 2 }
  end

  def test_utf8_ticket_voided_by_win31j_only_generation_and_special_button_cannot_reprepare
    network, form, _normal, special = harness

    prepared = @client.build_prepared(form, special, registration: BASE_REG, validation: BASE_VAL)
    @client.prepare(prepared, validation_base: BASE_VAL)
    old_ticket_id = prepared.ticket.id
    old_body = prepared.body.dup
    assert_equal 'UTF-8', prepared.encoding

    network.registration.change_generation!(generation: 2, charsets: ['Windows-31J'])
    network.validation.change_generation!(generation: 2, charsets: ['Windows-31J'])

    error = assert_raises(Mechanize::Ledger::TicketRejected) do
      @client.submit(prepared, registration_base: BASE_REG)
    end
    assert_includes [409, 415], error.status

    rejected = network.registration.recorder.records.reverse.find do |record|
      record.ticket_id == old_ticket_id && record.method == 'POST'
    end
    assert rejected
    assert_equal old_body, rejected.raw_body
    assert_equal old_body.bytesize, rejected.raw_body.bytesize
    assert_equal 0, network.registration.items.size

    prepared.invalidate_ticket!

    conflict = assert_raises(Mechanize::Ledger::NegotiationConflict) do
      @client.build_prepared(form, special, registration: BASE_REG, validation: BASE_VAL)
    end
    blocker = conflict.decision.blocking_controls.find { |entry| entry[:control_value] == UTF8_ONLY }
    assert blocker
    assert_equal 'Windows-31J', blocker[:charset]
    assert_equal '2603', blocker[:codepoint]
  end

  def test_old_ticket_cannot_be_reused_with_a_different_encoding
    network, form, normal, _special = harness
    prepared = prepare_normal(network, form, normal)

    wrong_body = Mechanize::Ledger::WireCodec.build_body(prepared.pairs, 'UTF-8')
    refute_equal prepared.body, wrong_body

    headers = {
      'Content-Type' => 'application/x-www-form-urlencoded; charset=UTF-8',
      'Content-Length' => wrong_body.bytesize.to_s,
      Mechanize::Ledger::PROTOCOL_HEADER_ENCODING => 'UTF-8',
      Mechanize::Ledger::PROTOCOL_HEADER_TICKET => prepared.ticket.id,
      Mechanize::Ledger::PROTOCOL_HEADER_GENERATION => '1'
    }

    error = assert_raises(Mechanize::ResponseCodeError) do
      @agent.request_with_entity(:post, "#{BASE_REG}/ledger/submit", wrong_body, headers)
    end
    assert_equal '409', error.response_code
    assert_equal 0, network.registration.items.size

    payload = @client.submit(prepared, registration_base: BASE_REG)
    assert_equal 'ITEM-0001', payload['item']['id']
    assert_equal 1, network.registration.items.size
  end

  def test_special_button_with_windows31j_only_is_an_unreconcilable_control
    network, form, _normal, special = harness(
      registration_charsets: ['Windows-31J'],
      validation_charsets: ['Windows-31J']
    )

    error = assert_raises(Mechanize::Ledger::NegotiationConflict) do
      @client.build_prepared(form, special, registration: BASE_REG, validation: BASE_VAL)
    end

    decision = error.decision
    refute decision.success?
    blocker = decision.blocking_controls.find do |entry|
      entry[:control_name] == 'commit' && entry[:control_value] == UTF8_ONLY
    end
    assert blocker
    assert_equal 'Windows-31J', blocker[:charset]
    assert_equal '2603', blocker[:codepoint]
    assert_includes error.message, UTF8_ONLY
    assert_includes error.message, 'Windows-31J'

    prepare_posts = network.validation.recorder.records.select do |record|
      record.target.end_with?('/ledger/prepare')
    end
    assert_empty prepare_posts
    assert_equal 0, network.registration.items.size
  end

  def test_body_limit_blocks_both_desks_from_reading_same_body
    network, form, normal, _special = harness(max_body_bytes: 8)

    error = assert_raises(Mechanize::Ledger::NegotiationConflict) do
      @client.build_prepared(form, normal, registration: BASE_REG, validation: BASE_VAL)
    end

    limit_blockers = error.decision.diagnosis.select { |blocker| blocker[:kind] == :limit }
    assert limit_blockers.any? { |blocker| blocker[:desk] == 'registration' && blocker[:limit] == 8 && blocker[:actual] > 8 }
    assert limit_blockers.any? { |blocker| blocker[:desk] == 'validation' && blocker[:limit] == 8 && blocker[:actual] > 8 }
  end

  def test_form_convenience_methods_drive_prepare_and_submit
    network, form, normal, _special = harness

    prepared = form.ledger_prepare(BASE_VAL, normal, BASE_REG, client: @client)
    assert prepared.ticket
    assert_equal 'Windows-31J', prepared.encoding

    payload = form.ledger_submit(prepared, BASE_REG, client: @client)
    assert_equal 'ITEM-0001', payload['item']['id']
    assert_equal 1, network.registration.items.size
  end

  def test_form_ledger_deliver_happy_path
    network, form, normal, _special = harness

    result = form.ledger_deliver(BASE_REG, BASE_VAL, normal, client: @client)

    refute result.retried
    assert_equal 'ITEM-0001', result.submit_payload['item']['id']
    assert_equal 1, network.registration.items.size
  end

  def test_deliver_automatically_voids_ticket_and_reprepares_after_generation_change
    network, form, normal, _special = harness
    registration = network.registration
    original_handle = Mechanize::Ledger::DoubleDesk.instance_method(:handle)
    submit_attempts = 0

    registration.define_singleton_method(:handle) do |request|
      if request.method.to_s.upcase == 'POST' && URI.parse(request.path).path == '/ledger/submit'
        submit_attempts += 1
        if submit_attempts == 1
          network.registration.change_generation!(generation: 2, charsets: ['Windows-31J'])
          network.validation.change_generation!(generation: 2, charsets: ['Windows-31J'])
        end
      end
      original_handle.bind(registration).call(request)
    end

    result = @client.deliver(form, normal, registration_base: BASE_REG, validation_base: BASE_VAL)

    assert result.retried
    assert_equal 2, result.prepared.registration_caps.generation
    assert_equal 'Windows-31J', result.prepared.encoding
    assert_equal 1, network.registration.items.size
    assert_equal 'ITEM-0001', result.submit_payload['item']['id']

    statuses = network.registration.recorder.records
                      .select { |record| record.method == 'POST' && record.target.end_with?('/ledger/submit') }
                      .map(&:status)
    assert_equal [409, 201], statuses
  end

  def test_plain_mechanize_form_submit_still_works_against_echo_double
    network, form, normal, _special = harness

    network.registration.instance_eval do
      def handle(request)
        if request.method.to_s.upcase == 'POST' && URI.parse(request.path).path == '/echo'
          charset = request.header('X-Ledger-Encoding') ||
                    (request.header('Content-Type').to_s[/charset=([^;]+)/i, 1] || 'UTF-8')
          pairs = Mechanize::Ledger::WireCodec.read_pairs(request.body, charset)
          return Mechanize::Ledger::DoubleResponse.new(
            status: 200,
            headers: { 'Content-Type' => 'application/json; charset=utf-8' },
            body: JSON.generate('fields' => pairs, 'raw' => request.body)
          )
        end
        super
      end
    end

    form.action = "#{BASE_REG}/echo"
    page = @agent.submit(form, normal)

    assert_equal 200, page.code.to_i
    payload = JSON.parse(page.body)
    assert_equal [['温度', '21'], ['温度', '22'], ['commit', NORMAL]], payload['fields']
  end
end
