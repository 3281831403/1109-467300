from __future__ import print_function

import os
import shutil
import tempfile
import unittest

import f90nml
from f90nml.ingest import ingest
from f90nml.provenance import Provenance


class ProvenanceTest(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self._cwd = os.getcwd()
        os.chdir(self.tmpdir)

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self.tmpdir)

    def _read(self, text, row_major=False):
        parser = f90nml.Parser()
        parser.provenance = True
        parser.row_major = row_major
        return parser.reads(text)

    def _write(self, name, text):
        with open(name, 'w') as nml_file:
            nml_file.write(text)
        return name

    def test_negative_start_first_cell(self):
        nml = self._read('&n a(-1) = 1 /')
        ledger = nml['n'].provenance
        cell = ledger.variable('a').cell((0,))
        self.assertEqual(cell.logical, (-1,))
        self.assertEqual(cell.value, 1)
        self.assertEqual(str(cell.source), 'v0:g0:s0')
        self.assertTrue(cell.confirmed)

    def test_sparse_null_does_not_overwrite(self):
        nml = self._read(
            '&n\n'
            ' a(-1:0) = 1, 2\n'
            ' a(0) = \n'
            '/\n'
        )
        self.assertEqual(nml['n']['a'], [1, 2])
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').cell((1,)).value, 2)
        self.assertEqual(str(ledger.variable('a').cell((1,)).source),
                         'v0:g0:s0')

    def test_duplicate_sections_keep_group_order(self):
        nml = self._read(
            '&n\n a(-1:0) = 1, 2\n/\n'
            '&n\n a(0) = \n/\n'
        )
        groups = list(nml['n'])
        self.assertEqual(groups[0]['a'], [1, 2])
        self.assertEqual(groups[1]['a'], [None])
        self.assertEqual(nml._cogroups['n'], ['_grp_n_0', '_grp_n_1'])

    def test_two_cell_overwrite(self):
        nml = self._read(
            '&n\n'
            ' a(-1:0) = 1, 2\n'
            ' a(0) = 3, 4\n'
            '/\n'
        )
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').cell((1,)).value, 3)
        self.assertEqual(ledger.variable('a').cell((2,)).value, 4)
        self.assertEqual(nml['n']['a'], [1, 3, 4])
        self.assertEqual(str(ledger.variable('a').cell((1,)).source),
                         'v0:g0:s1')

    def test_row_major_logical_mapping(self):
        nml = self._read('&n a(0:1,0:1) = 1, 2, 3, 4 /', row_major=True)
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').order, 'row_major')
        self.assertEqual(ledger.variable('a').cell((0, 1)).logical, (0, 1))
        self.assertEqual(ledger.variable('a').cell((1, 0)).logical, (1, 0))

    def test_column_major_three_rows(self):
        nml = self._read('&n a(0:1,0:2) = 1, 2, 3, 4, 5, 6 /')
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').cell((1, 0)).logical, (0, 1))
        self.assertEqual(ledger.variable('a').cell((2, 0)).logical, (0, 2))

    def test_column_major_logical_mapping(self):
        nml = self._read('&n a(0:1,0:1) = 1, 2, 3, 4 /')
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').cell((0, 1)).logical, (1, 0))
        self.assertEqual(ledger.variable('a').cell((1, 0)).logical, (0, 1))

    def test_ambiguity_conflicting_with_signed_cell(self):
        # Every possible placement collides with the signed a(1) cell.  The
        # parser still stores the later values, but the ledger must not
        # present them as confirmed.
        nml = self._read('&n a(1) = 5 a = 1, 2 /')
        ledger = nml['n'].provenance
        self.assertEqual(ledger.variable('a').cell((0,)).value, 1)
        self.assertFalse(ledger.variable('a').cell((0,)).confirmed)
        self.assertIn('Unresolved receipts', ledger.report())

    def test_ambiguity_reported(self):
        nml = self._read('&n a = 1, 2 /')
        ledger = nml['n'].provenance
        self.assertFalse(ledger.variable('a').cell((0,)).confirmed)
        self.assertIn('UNCONFIRMED', ledger.report())
        self.assertIn('Unconfirmed positions', ledger.report())

    def test_ingest_receive_order(self):
        paths = [
            self._write('v0.nml', '&cal a(-1) = 1 /\n'),
            self._write('v1.nml',
                        '&cal a(-1:0) = 1, 2 /\n'
                        '&cal a(0) = /\n'),
            self._write('v2.nml', '&cal a(0:1) = 3, 4 /\n'),
        ]
        nml, ledger = ingest(paths)
        var = ledger.variable('a')
        self.assertEqual(var.cell((0,)).logical, (-1,))
        self.assertEqual(var.cell((0,)).value, 1)
        self.assertEqual(var.cell((1,)).value, 3)
        self.assertEqual(var.cell((2,)).value, 4)
        self.assertEqual(str(var.cell((0,)).source), 'v1:g0:s0')
        self.assertEqual(str(var.cell((2,)).source), 'v2:g0:s0')

    def test_ingest_reader_order(self):
        paths = [
            self._write('c0.nml', '&cal a(0:1,0:1) = 1, 2, 3, 4 /\n'),
        ]
        nml, ledger = ingest(paths, row_major=True)
        self.assertEqual(ledger.reader, 'row_major')
        var = ledger.variable('a')
        self.assertEqual(var.cell((0, 1)).logical, (0, 1))

    def test_ingest_keeps_default_cells(self):
        paths = [
            self._write('d0.nml', '&cal a(-1:1) = 1, 2, 3 /\n'),
            self._write('d1.nml', '&cal a(-1) = /\n'),
        ]
        nml, ledger = ingest(paths)
        var = ledger.variable('a')
        self.assertEqual(var.cell((0,)).logical, (-1,))
        self.assertEqual(var.cell((0,)).value, 1)
        self.assertEqual(str(var.cell((0,)).sparse_source), 'v1:g0:s0')

    def test_ingest_two_cell_rewrite(self):
        paths = [
            self._write('r0.nml', '&cal a(-1:0) = 1, 2 /\n'),
            self._write('r1.nml', '&cal a(-1:0) = 3, 4 /\n'),
        ]
        nml, ledger = ingest(paths)
        self.assertEqual(nml['cal']['a'], [3, 4])
        var = ledger.variable('a')
        self.assertEqual(str(var.cell((0,)).source), 'v1:g0:s0')
        self.assertEqual(str(var.cell((1,)).source), 'v1:g0:s0')

    def test_ingest_ambiguity_resolved_by_signed_cell(self):
        paths = [
            self._write('a0.nml', '&cal a(2) = 5 /\n'),
            self._write('a1.nml', '&cal a = 1, 2 /\n'),
        ]
        nml, ledger = ingest(paths)
        self.assertEqual(nml['cal']['a'], [1, 2, 5])
        var = ledger.variable('a')
        self.assertEqual(var.cell((0,)).value, 1)
        self.assertEqual(var.cell((2,)).value, 5)
        self.assertTrue(var.cell((0,)).confirmed)
        self.assertEqual(len(ledger.unresolved), 0)

    def test_ingest_ambiguous_receipt(self):
        paths = [
            self._write('a0.nml', '&cal a(1) = 5 /\n'),
            self._write('a1.nml', '&cal a = 1, 2 /\n'),
        ]
        nml, ledger = ingest(paths)
        self.assertEqual(nml['cal']['a'], [5])
        self.assertEqual(len(ledger.unresolved), 2)
        self.assertIn('Unresolved receipts', ledger.report())


if __name__ == '__main__':
    unittest.main()
