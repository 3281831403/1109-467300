import unittest

from fitparse import FitFile
from fitparse.processors import FitFileDataProcessor
from fitparse.receipts import (
    MessageProcessingReceipt, ProcessingStage, ReportConfig, ReportReceipt,
)
from fitparse.records import BaseType, Field, FieldData

from test import generate_fitfile, generate_messages


def make_field_data(name, value=2, units='m', type_name='custom_type',
                    def_num=0):
    field_type = BaseType(
        name=type_name, identifier=0x02, fmt='B', parse=lambda raw: raw)
    field = Field(
        name=name, type=field_type, def_num=def_num, scale=None, offset=None,
        units=units, components=None, subfields=None,
    )
    return FieldData(
        field_def=None, field=field, parent_field=None, value=value,
        raw_value=value, units=units,
    )


class StageProcessor(FitFileDataProcessor):
    def __init__(self):
        self.calls = []

    def process_type_custom_type(self, field_data):
        self.calls.append(('type', field_data.name))
        if field_data.name == 'b':
            field_data.value = 4

    def process_field_b(self, field_data):
        self.calls.append(('field', field_data.name))
        field_data.value = 9
        field_data.units = 'other'
        raise AttributeError('calibration entry missing')

    def process_field_d(self, field_data):
        self.calls.append(('field', field_data.name))
        field_data.value = None

    def process_units_m(self, field_data):
        self.calls.append(('unit', field_data.name))
        if field_data.value is not None:
            field_data.value += 100


class ReceiptTestCase(unittest.TestCase):

    def test_absent_field_callback_still_runs_unit_stage(self):
        processor = StageProcessor()
        field_data = make_field_data('a')
        receipt = processor.run_field_processors(
            field_data, collect_receipts=True)

        self.assertIsInstance(receipt, object)
        self.assertTrue(receipt.succeeded)
        self.assertIsNone(receipt.error)
        self.assertEqual(field_data.value, 102)
        self.assertEqual(receipt.value, 102)
        self.assertEqual(
            receipt.completed_stages, [ProcessingStage.TYPE,
                                       ProcessingStage.UNIT])
        self.assertIn(ProcessingStage.FIELD, receipt.skipped_stages)

    def test_failed_stage_rolls_back_to_last_complete_value(self):
        processor = StageProcessor()
        field_data = make_field_data('b')
        receipt = processor.run_field_processors(
            field_data, collect_receipts=True)

        self.assertTrue(receipt.failed)
        self.assertEqual(receipt.failed_stage, ProcessingStage.FIELD)
        self.assertEqual(receipt.stage, ProcessingStage.FIELD)
        self.assertEqual(receipt.last_stage, ProcessingStage.TYPE)
        self.assertEqual(receipt.value, 4)
        self.assertEqual(field_data.value, 4)
        self.assertEqual(field_data.units, 'm')
        self.assertIsInstance(receipt.error, AttributeError)
        self.assertEqual(str(receipt.error), 'calibration entry missing')
        self.assertEqual(receipt.completed_stages, [ProcessingStage.TYPE])
        self.assertNotIn(('unit', 'b'), processor.calls)

    def test_sibling_field_continues_after_failure(self):
        processor = StageProcessor()
        b = make_field_data('b')
        c = make_field_data('c')
        b_receipt = processor.run_field_processors(b, collect_receipts=True)
        c_receipt = processor.run_field_processors(c, collect_receipts=True)

        self.assertTrue(b_receipt.failed)
        self.assertTrue(c_receipt.succeeded)
        self.assertEqual(c.value, 102)
        self.assertEqual(c_receipt.value, 102)

    def test_none_from_normal_callback_is_not_a_failure(self):
        processor = StageProcessor()
        field_data = make_field_data('d')
        receipt = processor.run_field_processors(
            field_data, collect_receipts=True)

        self.assertTrue(receipt.succeeded)
        self.assertFalse(receipt.failed)
        self.assertIsNone(field_data.value)
        self.assertIsNone(receipt.value)

    def test_report_dependencies(self):
        processor = StageProcessor()
        fields = []
        for name in ('a', 'b', 'c'):
            field_data = make_field_data(name)
            field_data.receipt = processor.run_field_processors(
                field_data, collect_receipts=True)
            fields.append(field_data.receipt)

        receipt = MessageProcessingReceipt(
            name='record', mesg_num=20, field_receipts=fields)

        blocked = ReportReceipt('needs_b', ['b'], receipt.field_receipts)
        allowed = ReportReceipt('needs_a_c', ['a', 'c'], receipt.field_receipts)
        missing = ReportReceipt('needs_a_z', ['a', 'z'], receipt.field_receipts)

        self.assertTrue(blocked.not_computed)
        self.assertFalse(blocked.signable)
        self.assertEqual(blocked.failed_dependencies, ['b'])
        self.assertIsInstance(blocked.error, AttributeError)

        self.assertTrue(allowed.computed)
        self.assertTrue(allowed.signable)
        self.assertEqual(allowed.status, 'computed')

        self.assertTrue(missing.not_computed)
        self.assertEqual(missing.missing_dependencies, ['z'])

    def test_explicit_report_config(self):
        config = ReportConfig(
            reports={
                'broken': ['b'],
                'healthy': ['a', 'c'],
            },
            message_dependencies={'file_id': ['serial_number']},
        )

        self.assertEqual(config.dependencies_for('file_id', 'process_message_file_id'),
                         ['serial_number'])
        self.assertEqual(dict(config.reports_for('file_id')), {
            'broken': ['b'], 'healthy': ['a', 'c'],
        })

    def test_disabled_receipts_preserve_old_processing(self):
        processor = StageProcessor()
        field_data = make_field_data('b')
        self.assertIsNone(processor.run_field_processors(field_data))

        self.assertEqual(field_data.value, 9)
        self.assertEqual(field_data.units, 'other')
        self.assertIsNone(field_data.receipt)


class FitFileReceiptTestCase(unittest.TestCase):

    def test_receipts_available_from_messages(self):
        fit_data = generate_fitfile(generate_messages(
            mesg_num=0, local_mesg_num=1, field_defs=[
                (3, 'uint32z'), (1, 'uint16'),
            ],
            data=[[558069241, 1]],
        ))

        fitfile = FitFile(fit_data, collect_receipts=True)
        fitfile.parse()

        message = [m for m in fitfile.messages if len(m.fields) == 2][0]
        self.assertEqual(message.name, 'file_id')
        self.assertIsNotNone(message.receipt)
        self.assertEqual(message.receipt.name, 'file_id')
        self.assertIs(message.get_receipt('serial_number'),
                      message.receipt.get('serial_number'))
        self.assertIs(message.get_field_receipt('serial_number'),
                      message.receipt.get('serial_number'))
        self.assertIs(message.get_receipt(), message.receipt)
        self.assertEqual(
            [r for r in fitfile.get_receipts('file_id')
             if len(r) == 2][0], message.receipt)

    def test_message_dependency_and_reports(self):
        class DependencyProcessor(FitFileDataProcessor):
            message_dependencies = {'file_id': ['serial_number']}
            report_config = {
                'reports': {
                    'broken': ['serial_number'],
                    'healthy': ['manufacturer'],
                },
            }

            def __init__(self):
                self.message_calls = 0

            def process_field_serial_number(self, field_data):
                field_data.value = 'half-cleaned'
                raise AttributeError('no calibration row')

            def process_message_file_id(self, data_message):
                self.message_calls += 1

        fit_data = generate_fitfile(generate_messages(
            mesg_num=0, local_mesg_num=1, field_defs=[
                (3, 'uint32z'), (1, 'uint16'),
            ],
            data=[[558069241, 1]],
        ))

        processor = DependencyProcessor()
        fitfile = FitFile(
            fit_data, collect_receipts=True, data_processor=processor)
        fitfile.parse()

        message = fitfile.messages[1]
        self.assertTrue(message.receipt.field_receipts['serial_number'].failed)
        self.assertEqual(message.receipt.stage, ProcessingStage.COMPLETE)
        self.assertFalse(message.receipt.computed)
        self.assertFalse(message.receipt.signable)

        broken = message.receipt.get_report('broken')
        healthy = message.receipt.get_report('healthy')
        self.assertFalse(broken.signable)
        self.assertTrue(healthy.signable)
        self.assertEqual(processor.message_calls, 0)

    def test_receipts_do_not_rerun_callbacks(self):
        class CountingProcessor(FitFileDataProcessor):
            def __init__(self):
                self.type_calls = 0
                self.field_calls = 0
                self.unit_calls = 0

            def process_type_uint32z(self, field_data):
                self.type_calls += 1

            def process_field_serial_number(self, field_data):
                self.field_calls += 1

            def process_units_None(self, field_data):
                self.unit_calls += 1

        fit_data = generate_fitfile(generate_messages(
            mesg_num=0, local_mesg_num=1, field_defs=[(3, 'uint32z')],
            data=[[558069241]],
        ))
        processor = CountingProcessor()
        fitfile = FitFile(
            fit_data, collect_receipts=True, data_processor=processor)
        fitfile.parse()

        first = [m for m in fitfile.messages if len(m.fields) == 1][0]
        type_calls = processor.type_calls
        field_calls = processor.field_calls
        first.receipt.get('serial_number').value
        first.get_receipt('serial_number').stage
        fitfile.messages
        fitfile.get_receipts('file_id')

        second = next(
            m for m in fitfile.get_messages('file_id') if len(m.fields) == 1)
        self.assertIs(first, second)
        self.assertEqual(processor.type_calls, type_calls)
        self.assertEqual(processor.field_calls, field_calls)


if __name__ == '__main__':
    unittest.main()
