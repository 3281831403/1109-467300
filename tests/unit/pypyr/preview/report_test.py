"""report.py unit tests."""
from pypyr.preview import format_report, preview_file_reads

INTAKE = 'tests/pipelines/preview/intake.yaml'
MUTATOR = 'tests/pipelines/preview/mutator.yaml'


def test_report_sections_and_conditions():
    """The desk report lists the two read categories with conditions."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42'},
        domains={'kind': ['local', 'remote']})
    text = format_report(result, pipeline_path=INTAKE)

    assert 'File preview: ' + INTAKE in text
    assert 'Read on every possible input:' in text
    assert '(none)' in text
    assert 'Read only under these input conditions:' in text
    assert "kind == 'local'" in text
    assert 'example config:' in text
    assert "kind='local'" in text


def test_report_unknown_region_keeps_prior_reads():
    """An opaque step is reported with the reads already proven before it."""
    result = preview_file_reads(
        MUTATOR, known={'batch': 'B-42'},
        domains={'kind': ['local', 'remote']})
    text = format_report(result)

    assert 'Cannot be determined past these custom steps:' in text
    assert 'arb.custom.kind_mutator' in text
    assert 'files already certain before this point:' in text
    assert 'B-42.txt' in text


def test_report_unconditional_section():
    """A fully known input moves forced reads into the first section."""
    result = preview_file_reads(
        INTAKE, known={'batch': 'B-42', 'kind': 'local'})
    text = format_report(result)

    section = text.split('Read on every possible input:')[1].split(
        'Read only under these input conditions:')[0]
    assert 'B-42.csv' in section
