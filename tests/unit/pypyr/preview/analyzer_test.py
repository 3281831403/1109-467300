"""analyzer.py unit tests, including the three acceptance scenarios."""
import os

from pypyr.dsl import PyString
from pypyr.preview import load_pipeline_body, preview_file_reads
from pypyr.preview.analyzer import PreviewAnalyzer

FIXTURE_DIR = os.path.join('tests', 'pipelines', 'preview')
INTAKE = os.path.join(FIXTURE_DIR, 'intake.yaml')
MUTATOR = os.path.join(FIXTURE_DIR, 'mutator.yaml')
LINEFLAGS = os.path.join(FIXTURE_DIR, 'lineflags.yaml')


def _names(result):
    """Resolved file basenames across both read categories."""
    return sorted(os.path.basename(r.path)
                  for r in result.unconditional + result.conditional)


# region scenario 1: switch / call / jump / fileRead
def test_intake_kind_unknown_lists_local_and_backfill_only():
    """Missing kind: local invoice and backfill reads; dead reads excluded."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42'},
        domains={'kind': ['local', 'remote']})

    assert result.unconditional == []
    assert _names(result) == sorted([
        'B-42.csv',      # local invoice
        'B-42.json',     # backfill group really reads this
        'B-42.log',      # post_backfill via jump
    ])

    # the guard-only remote stamp is never reachable from real paths
    assert not any('remote-stamp' in r.path
                   for r in result.unconditional + result.conditional)
    # nodes physically after a jump are not blindly merged in
    assert not any('never-opened-after-jump' in r.path
                   for r in result.unconditional + result.conditional)
    assert not any('never-from-remote-group' in r.path
                   for r in result.unconditional + result.conditional)


def test_intake_unknown_kind_conditions_and_witnesses():
    """Each conditional read carries a checkable condition and a witness."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42'},
        domains={'kind': ['local', 'remote']})

    by_name = {os.path.basename(r.path): r for r in result.conditional}

    invoice = by_name['B-42.csv']
    assert "kind == 'local'" in invoice.condition
    assert invoice.free_variables == ('kind',)
    assert invoice.witness['kind'] == 'local'
    assert invoice.witness['batch'] == 'B-42'

    for remote_name in ('B-42.json', 'B-42.log'):
        record = by_name[remote_name]
        assert record.witness['kind'] == 'remote'
        assert record.free_variables == ('kind',)


def test_intake_kind_local_is_unconditional_and_skips_remote_stamp():
    """With kind pinned to local, the invoice read is forced."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42', 'kind': 'local'})

    assert _names(result) == ['B-42.csv']
    assert os.path.basename(result.unconditional[0].path) == 'B-42.csv'
    assert result.conditional == []
    assert not any('remote-stamp' in r.path
                   for r in result.unconditional)


def test_intake_kind_remote_jumps_before_stamp_group():
    """Remote jumps to backfill; stamp group and invoice never run."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42', 'kind': 'remote'})

    assert _names(result) == ['B-42.json', 'B-42.log']
    assert not any('remote-stamp' in r.path
                   for r in result.unconditional)
    assert not any(r.path.endswith('B-42.csv')
                   for r in result.unconditional)
# endregion


# region scenario 2: opaque custom step
def test_mutator_keeps_prior_reads_and_marks_unknown_region():
    """Reads before the custom step stay; downstream reads cannot be judged."""
    result = preview_file_reads(
        MUTATOR, known={'batch': 'B-42'},
        domains={'kind': ['local', 'remote']})

    assert _names(result) == ['B-42.txt']
    assert len(result.unknown_regions) == 1
    region = result.unknown_regions[0]
    assert region.step_name == 'arb.custom.kind_mutator'
    assert region.group == 'steps'
    assert [os.path.basename(p) for p in region.reads_before] == ['B-42.txt']
    # the switch tails behind the mutator are not asserted as reads
    assert not any('local-tail' in r.path or 'remote-tail' in r.path
                   for r in result.unconditional + result.conditional)
# endregion


# region scenario 3: repeated flag checks with fixed reassignment
def test_line_flags_respect_effective_value_at_each_position():
    """Same-named flag is evaluated pre and post assignment independently."""
    domains = {
        'route_north': [True, False],
        'route_south': [True, False],
        'platform_a': [True, False],
        'platform_b': [True, False],
    }
    constraints = {
        'together': [('platform_a', 'platform_b')],
        'mutex': [('route_north', 'route_south')],
    }
    result = preview_file_reads(
        LINEFLAGS, known={'batch': 'B-42'}, domains=domains,
        constraints=constraints)

    # after the fixed assignment route_north is False: this read is forced
    assert [os.path.basename(r.path)
            for r in result.unconditional] == ['after-assignment-B-42.csv']

    by_name = {os.path.basename(r.path): r for r in result.conditional}
    assert by_name['north-B-42.csv'].witness['route_north'] is True
    # mutex: opening north means south stays closed
    assert by_name['north-B-42.csv'].witness.get('route_south') is False
    assert by_name['south-B-42.csv'].witness['route_south'] is True
    assert by_name['south-B-42.csv'].witness.get('route_north') is False

    # together: opening one platform opens the other in the same witness
    platform_a = by_name['platform-a-B-42.json'].witness
    assert platform_a['platform_a'] is True
    assert platform_a['platform_b'] is True

    # the post-assignment north read can never run
    assert not any('north-again' in r.path
                   for r in result.unconditional + result.conditional)
# endregion


def test_relative_paths_resolve_next_to_pipeline():
    """fileRead paths resolve against the pipeline directory."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-7', 'kind': 'local'})
    record = result.unconditional[0]
    assert record.path.endswith(os.path.join('preview', 'invoice',
                                             'B-7.csv'))
    assert os.path.isabs(record.path)


def test_unresolved_token_is_kept_and_flagged():
    """An unknown substitution stays literal and is reported as unresolved."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'in/{missing}.dat', 'key': 'k'}}}
        ]
    }
    analyzer = PreviewAnalyzer(body, FIXTURE_DIR)
    result = analyzer.analyze({'batch': 'B-1'})
    record = result.unconditional[0]
    assert record.path.endswith('in/{missing}.dat')
    assert record.unresolved_tokens == ('missing',)


def test_run_guard_forks_and_skip_blocks():
    """run/skip decorators produce only the feasible guarded reads."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'run': PyString('open_it'),
             'in': {'fileRead': {'path': 'a.txt', 'key': 'a'}},
             },
            {'name': 'pypyr.steps.fileread',
             'skip': PyString('skip_it'),
             'in': {'fileRead': {'path': 'b.txt', 'key': 'b'}}},
        ]
    }
    analyzer = PreviewAnalyzer(
        body, FIXTURE_DIR,
        domains={'open_it': [True, False], 'skip_it': [True, False]})
    result = analyzer.analyze({})

    by_name = {os.path.basename(r.path): r for r in result.conditional}
    assert by_name['a.txt'].witness['open_it'] is True
    assert by_name['b.txt'].witness['skip_it'] is False


def test_switch_default_runs_when_no_case_matches():
    """A default case is reachable behind the falsehood of prior cases."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.switch',
             'in': {'switch': [
                 {'case': PyString("kind == 'local'"), 'call': 'g1'},
                 {'default': 'g2'}]}},
        ],
        'g1': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g1.txt', 'key': 'x'}}},
        ],
        'g2': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g2.txt', 'key': 'x'}}},
        ],
    }
    analyzer = PreviewAnalyzer(body, FIXTURE_DIR,
                               domains={'kind': ['local', 'remote']})
    result = analyzer.analyze({})
    names = _names(result)
    assert 'g1.txt' in names and 'g2.txt' in names
    g2 = next(r for r in result.conditional
              if os.path.basename(r.path) == 'g2.txt')
    assert g2.witness['kind'] == 'remote'


def test_jump_with_success_group_chain():
    """A jump runs its success group after the jump target completes."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.jump',
             'in': {'jump': {'groups': 'g1', 'success': 'g2'}}},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'dead.txt', 'key': 'x'}}},
        ],
        'g1': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g1.txt', 'key': 'x'}}},
        ],
        'g2': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g2.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(body, FIXTURE_DIR).analyze({})
    assert _names(result) == ['g1.txt', 'g2.txt']


def test_stopstepgroup_returns_to_caller():
    """StopStepGroup ends only the called group; the caller resumes."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.call', 'in': {'call': 'g1'}},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'after-call.txt', 'key': 'x'}}},
        ],
        'g1': [
            {'name': 'pypyr.steps.stopstepgroup'},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g1-dead.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(body, FIXTURE_DIR).analyze({})
    assert _names(result) == ['after-call.txt']


def test_guarded_stop_forks_into_halt_and_continue():
    """A conditional stop both halts one path and lets the other continue."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.stop',
             'run': PyString('stop_now'),
             'in': {}},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'after-stop.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR,
        domains={'stop_now': [True, False]}).analyze({})
    # only the stop_now=False path reaches the read, and it stays conditional
    assert [os.path.basename(r.path)
            for r in result.conditional] == ['after-stop.txt']
    assert result.conditional[0].witness['stop_now'] is False
    assert result.unconditional == []


def test_unknown_switch_expression_does_not_guess():
    """An unanalyzable case is skipped rather than assumed reachable."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.switch',
             'in': {'switch': [
                 {'case': PyString("open('x')"), 'call': 'g1'}]}},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'fallthrough.txt', 'key': 'x'}}},
        ],
        'g1': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'g1.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(body, FIXTURE_DIR).analyze({})
    # the unsafe case never fires; switch falls through to the next step
    assert _names(result) == ['fallthrough.txt']


def test_load_pipeline_body_parses_py_tags():
    """The loader round-trips !py tags used by the fixtures."""
    body = load_pipeline_body(INTAKE)
    assert 'steps' in body
    case = body['steps'][0]['in']['switch'][0]['case']
    assert getattr(case, 'yaml_tag', None) == '!py'


def test_call_target_substitution_resolves_from_domains():
    """A formatted call group name resolves to each allowed option."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.call',
             'in': {'call': '{which_group}'}},
        ],
        'g_local': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'local.txt', 'key': 'x'}}},
        ],
        'g_remote': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'remote.txt', 'key': 'x'}}},
        ],
    }
    analyzer = PreviewAnalyzer(
        body, FIXTURE_DIR,
        domains={'which_group': ['g_local', 'g_remote']})
    result = analyzer.analyze({})
    names = _names(result)
    assert names == ['local.txt', 'remote.txt']
    by_name = {os.path.basename(r.path): r for r in result.conditional}
    assert by_name['local.txt'].witness['which_group'] == 'g_local'
    assert by_name['remote.txt'].witness['which_group'] == 'g_remote'


def test_unresolvable_jump_target_is_unknown_region():
    """A jump depending on an unknown value blocks downstream judgment."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'before.txt', 'key': 'x'}}},
            {'name': 'pypyr.steps.jump',
             'in': {'jump': '{mystery_group}'}},
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'after.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(body, FIXTURE_DIR).analyze({})
    assert _names(result) == ['before.txt']
    region = result.unknown_regions[0]
    assert region.step_name == 'pypyr.steps.jump'
    assert [os.path.basename(p) for p in region.reads_before] == ['before.txt']


def test_assignment_step_overwrites_value_for_later_conditions():
    """An analyzed set step changes the value later predicates see."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'run': PyString('flag'),
             'in': {'fileRead': {'path': 'before.txt', 'key': 'x'}}},
            {'name': 'pypyr.steps.set',
             'in': {'set': {'flag': False}}},
            {'name': 'pypyr.steps.fileread',
             'run': PyString('flag'),
             'in': {'fileRead': {'path': 'after.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR, domains={'flag': [True, False]}).analyze({})
    # the post-assignment read is guarded by a fixed False, so never runs
    assert _names(result) == ['before.txt']
    record = result.conditional[0]
    assert record.witness['flag'] is True


def test_same_flag_checked_twice_before_reassignment_uses_one_value():
    """A field keeps one value along a path until explicitly rewritten."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'run': PyString('flag'),
             'in': {'fileRead': {'path': 'first.txt', 'key': 'x'}}},
            {'name': 'pypyr.steps.fileread',
             'run': PyString('flag'),
             'in': {'fileRead': {'path': 'second.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR, domains={'flag': [True, False]}).analyze({})
    by_name = {os.path.basename(r.path): r for r in result.conditional}
    # both reads share the same effective value on any single path
    assert by_name['first.txt'].witness['flag'] is True
    assert by_name['second.txt'].witness['flag'] is True
    assert len(result.conditional) == 2


def test_plain_substitution_keys_act_as_conditions():
    """Ordinary {key} expressions drive switch/run without any !py tags."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.switch', 'in': {'switch': [
                {'case': '{is_local}', 'call': 'lg'},
                {'case': '{is_remote}', 'call': 'rg'}]}},
        ],
        'lg': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'l.csv', 'key': 'x'}}},
        ],
        'rg': [
            {'name': 'pypyr.steps.fileread',
             'in': {'fileRead': {'path': 'r.csv', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR,
        domains={'is_local': [True, False],
                 'is_remote': [True, False]}).analyze({})
    by_name = {os.path.basename(r.path): r for r in result.conditional}
    assert '{is_local}' in by_name['l.csv'].condition
    assert by_name['l.csv'].witness['is_local'] is True
    assert by_name['r.csv'].witness['is_remote'] is True
    assert by_name['r.csv'].witness['is_local'] is False


def test_unrelated_flags_do_not_inflate_the_search():
    """Only names a condition mentions are solved, not every flag domain."""
    many_domains = {f'flag_{index}': [True, False] for index in range(40)}
    many_domains['target'] = [True, False]
    body = {
        'steps': [
            {'name': 'pypyr.steps.fileread',
             'run': PyString('target'),
             'in': {'fileRead': {'path': 'only-target.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR, domains=many_domains).analyze({})
    record = result.conditional[0]
    # the witness fixes only the referenced flag, not all 40
    assert record.witness == {'target': True}
    assert record.free_variables == ('target',)


def test_py_assignment_referencing_free_flag_stays_conditional():
    """A derived flag inherits the free status of the flag it reads."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.set',
             'in': {'set': {'derived': PyString('source_flag')}}},
            {'name': 'pypyr.steps.fileread',
             'run': PyString('derived'),
             'in': {'fileRead': {'path': 'derived.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(
        body, FIXTURE_DIR,
        domains={'source_flag': [True, False]}).analyze({})
    record = result.conditional[0]
    # the derived flag is not pinned, so the read stays conditional
    assert record.free_variables == ('derived',)
    # the witness is still a concrete, runnable assignment
    assert record.witness == {'derived': True}


def test_constant_assignment_pins_flag_for_later_reads():
    """An approved fixed assignment makes later reads unconditional."""
    body = {
        'steps': [
            {'name': 'pypyr.steps.set',
             'in': {'set': {'locked_flag': False}}},
            {'name': 'pypyr.steps.fileread',
             'run': PyString('not locked_flag'),
             'in': {'fileRead': {'path': 'locked.txt', 'key': 'x'}}},
        ],
    }
    result = PreviewAnalyzer(body, FIXTURE_DIR).analyze({})
    assert [os.path.basename(r.path) for r in result.unconditional] == [
        'locked.txt']
    assert result.conditional == []
