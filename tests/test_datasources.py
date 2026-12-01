# Copyright (c) 2023, Aalborg University (pygrametl@cs.aau.dk)
# All rights reserved.

# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:

# - Redistributions of source code must retain the above copyright notice, this
#   list of conditions and the following disclaimer.

# - Redistributions in binary form must reproduce the above copyright notice,
#   this list of conditions and the following disclaimer in the documentation
#   and/or other materials provided with the distribution.

# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

import pickle
import sqlite3
import unittest

import pygrametl
import pygrametl.drawntabletesting as dtt
from pygrametl.datasources import (
    CrossTabbingSource,
    CrosstabState,
    MappingSource,
    RevisioningCrossTabbingSource,
    SQLSource,
    SQLTransformingSource,
    UnpivotingSource,
)
from tests import utilities


class SQLSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.connection = utilities.get_connection()
        cls.connection_wrapper = pygrametl.ConnectionWrapper(cls.connection)
        cls.initial = dtt.Table(
            "book",
            """
        | id:int (pk) | title:text            | genre:text |
        | ----------- | --------------------- | ---------- |
        | 1           | Unknown               | Unknown    |
        | 2           | Nineteen Eighty-Four  | Novel      |
        | 3           | Calvin and Hobbes One | Comic      |
        | 4           | Calvin and Hobbes Two | Comic      |
        | 5           | The Silver Spoon      | Cookbook   |
        """,
        )
        cls.row_len = len(cls.initial)
        cls.column_len = len(cls.initial[0].keys())
        cls.names = list(cls.initial[0].keys())
        cls.initial.ensure()
        cls.query = "SELECT * FROM book"

    @classmethod
    def tearDownClass(cls):
        cls.connection_wrapper.close()

    def assert_all_rows_and_columns_returned(self, sql_source, names):
        row_counter = 0
        for row in sql_source:
            row_counter += 1
            self.assertEqual(self.column_len, len(row.keys()))
            self.assertEqual(names, list(row.keys()))
        self.assertEqual(self.row_len, row_counter)

    def test_with_default_arguments(self):
        sql_source = SQLSource(self.connection, self.query)
        self.assert_all_rows_and_columns_returned(sql_source, self.names)

    def test_with_correct_number_of_names(self):
        names = ["bid", "title", "genre"]
        sql_source = SQLSource(self.connection, self.query, names=names)
        self.assert_all_rows_and_columns_returned(sql_source, names)

    def test_with_too_few_names(self):
        with self.assertRaises(ValueError):
            sql_source = SQLSource(self.connection, self.query, names=["bid"])
            self.assert_all_rows_and_columns_returned(sql_source, self.names)

    def test_with_too_many_names(self):
        with self.assertRaises(ValueError):
            sql_source = SQLSource(
                self.connection,
                self.query,
                names=["bid", "title", "genre", "publisher"],
            )
            self.assert_all_rows_and_columns_returned(sql_source, self.names)

    def test_with_succeeding_initsql(self):
        sql_source = SQLSource(
            self.connection,
            self.query,
            initsql="CREATE TABLE author (name VARCHAR)",
        )
        self.assert_all_rows_and_columns_returned(sql_source, self.names)

    def test_with_failing_initsql(self):
        with self.assertRaises(sqlite3.OperationalError):
            SQLSource(
                self.connection,
                self.query,
                initsql="CREATE TABLE book (bid INTEGER)",
            )


class MappingSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Ensure other tests does not affect these tests
        utilities.remove_default_connection_wrapper()

    def setUp(self):
        self.input_list = [
            {"id": 1, "title": "Unknown", "genre": "Unknown"},
            {"id": 2, "title": "Nineteen Eighty-Four", "genre": "Novel"},
            {"id": 3, "title": "Calvin and Hobbes One", "genre": "Comic"},
            {"id": 4, "title": "Calvin and Hobbes Two", "genre": "Comic"},
            {"id": 5, "title": "The Silver Spoon", "genre": "Cookbook"},
        ]

    def test_mapping_single_callable(self):
        source = MappingSource(iter(self.input_list), {"id": lambda x: x + 1})
        expected = [
            {"id": 2, "title": "Unknown", "genre": "Unknown"},
            {"id": 3, "title": "Nineteen Eighty-Four", "genre": "Novel"},
            {"id": 4, "title": "Calvin and Hobbes One", "genre": "Comic"},
            {"id": 5, "title": "Calvin and Hobbes Two", "genre": "Comic"},
            {"id": 6, "title": "The Silver Spoon", "genre": "Cookbook"},
        ]

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(expected, list(source))

    def test_mapping_two_callables(self):
        source = MappingSource(
            iter(self.input_list),
            {"id": lambda x: x + 1, "genre": lambda x: x[0]},
        )
        expected = [
            {"id": 2, "title": "Unknown", "genre": "U"},
            {"id": 3, "title": "Nineteen Eighty-Four", "genre": "N"},
            {"id": 4, "title": "Calvin and Hobbes One", "genre": "C"},
            {"id": 5, "title": "Calvin and Hobbes Two", "genre": "C"},
            {"id": 6, "title": "The Silver Spoon", "genre": "C"},
        ]

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(expected, list(source))


class SQLTransformationSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input_list = [
            {"id": 1, "title": "Unknown", "genre": "Unknown"},
            {"id": 2, "title": "Nineteen Eighty-Four", "genre": "Novel"},
            {"id": 3, "title": "Calvin and Hobbes One", "genre": "Comic"},
            {"id": 4, "title": "Calvin and Hobbes Two", "genre": "Comic"},
            {"id": 5, "title": "The Silver Spoon", "genre": "Cookbook"},
        ]

        cls.expected_group_by_genre = [
            {"genre": "Comic", "COUNT(title)": 2},
            {"genre": "Cookbook", "COUNT(title)": 1},
            {"genre": "Novel", "COUNT(title)": 1},
            {"genre": "Unknown", "COUNT(title)": 1},
        ]

        # Ensure other tests does not affect these tests
        utilities.remove_default_connection_wrapper()

    def test_transform(self):
        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
        )

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(self.expected_group_by_genre, list(source))

    def test_transform_with_batch_size_of_one(self):
        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
            batchsize=1,
        )

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(self.expected_group_by_genre, list(source))

    def test_transform_with_batch_size_of_one_and_perbatch(self):
        expected_group_by_genre_per_batch = [
            {"genre": "Unknown", "COUNT(title)": 1},
            {"genre": "Novel", "COUNT(title)": 1},
            {"genre": "Comic", "COUNT(title)": 1},
            {"genre": "Comic", "COUNT(title)": 1},
            {"genre": "Cookbook", "COUNT(title)": 1},
        ]

        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
            batchsize=1,
            perbatch=True,
        )

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(expected_group_by_genre_per_batch, list(source))

    def test_transform_with_renamed_columns(self):
        expected_group_by_genre_renamed = [
            {"genre": "Comic", "count": 2},
            {"genre": "Cookbook", "count": 1},
            {"genre": "Novel", "count": 1},
            {"genre": "Unknown", "count": 1},
        ]

        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
            columnnames=["genre", "count"],
        )

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(expected_group_by_genre_renamed, list(source))

    def test_transform_with_pep_connection(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
            targetconnection=connection,
        )

        self.assertIsNone(pygrametl.getdefaulttargetconnection())
        self.assertEqual(self.expected_group_by_genre, list(source))

    def test_transform_with_connection_wrapper(self):
        connection_wrapper = utilities.ensure_default_connection_wrapper()
        self.addCleanup(connection_wrapper.close)
        source = SQLTransformingSource(
            iter(self.input_list),
            "book",
            "SELECT genre, COUNT(title) FROM book GROUP BY genre",
            targetconnection=connection_wrapper,
        )

        # Ensure this test does not affect the other tests even if it fails
        utilities.remove_default_connection_wrapper()
        self.assertEqual(self.expected_group_by_genre, list(source))


class UnpivotingSourceTest(unittest.TestCase):
    def test_unpivot_with_explicit_attributes(self):
        source = UnpivotingSource(
            [
                {"product": "A", "jan": 1, "feb": 2},
                {"product": "B", "jan": 3, "feb": 4},
            ],
            keyatts=("product",),
            unpivotatts=("jan", "feb"),
            nameatt="month",
            valueatt="sales",
        )

        expected = [
            {"product": "A", "month": "jan", "sales": 1},
            {"product": "A", "month": "feb", "sales": 2},
            {"product": "B", "month": "jan", "sales": 3},
            {"product": "B", "month": "feb", "sales": 4},
        ]
        self.assertEqual(expected, list(source))

    def test_unpivot_with_inferred_attributes(self):
        source = UnpivotingSource(
            [
                {"id": 1, "a": 10, "b": 20},
            ],
            keyatts="id",
        )

        expected = [
            {"id": 1, "name": "a", "value": 10},
            {"id": 1, "name": "b", "value": 20},
        ]
        self.assertEqual(expected, list(source))

    def test_unpivot_ignoring_none(self):
        source = UnpivotingSource(
            [
                {"id": 1, "a": None, "b": 20},
            ],
            keyatts="id",
            ignorenone=True,
        )

        expected = [
            {"id": 1, "name": "b", "value": 20},
        ]
        self.assertEqual(expected, list(source))

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            UnpivotingSource([], keyatts=("id",), nameatt="name", valueatt="name")

        with self.assertRaises(ValueError):
            UnpivotingSource([], keyatts=("name",), nameatt="name")

        with self.assertRaises(ValueError):
            UnpivotingSource([], keyatts=("id",), unpivotatts=("id",))


class RevisioningCrossTabbingSourceTest(unittest.TestCase):
    ROW_DOMAIN = ["北区", "南区", "西区"]
    COL_DOMAIN = ["滑落", "碰撞"]

    def _record(self, incident, revision, area, atype, count, revoked=False):
        return {
            "incident": incident,
            "revision": revision,
            "area": area,
            "type": atype,
            "count": count,
            "revoked": revoked,
        }

    def setUp(self):
        # 甲端 (endpoint 0)
        self.jia = [
            self._record("A", 1, "北区", "滑落", 3),       # position 0
            self._record("C", 1, "西区", "碰撞", 0),       # position 1
            self._record("A", 3, "南区", "碰撞", 4),       # position 2
        ]
        # 乙端 (endpoint 1)
        self.yi = [
            self._record("B", 1, "南区", "碰撞", 2),       # position 0
            self._record("A", 2, "北区", "滑落", 5),       # position 1 (stale)
            self._record("A", 3, "南区", "碰撞", 4),       # position 2 (duplicate)
            self._record("B", 2, "南区", "碰撞", 2, True),  # position 3 (revoke)
            self._record("B", 1, "南区", "碰撞", 2),       # position 4 (stale)
        ]

    def _make(self, sources, state=None):
        return RevisioningCrossTabbingSource(
            sources,
            rowvaluesatt="area",
            colvaluesatt="type",
            values="count",
            idatt="incident",
            revisionatt="revision",
            revokedatt="revoked",
            rowdomain=self.ROW_DOMAIN,
            coldomain=self.COL_DOMAIN,
            sortrows=True,
            sortcolumns=True,
            state=state,
        )

    def _expected(self, north_slip, north_hit, south_slip, south_hit, west_hit):
        return [
            {"area": "北区", "滑落": north_slip, "碰撞": north_hit},
            {"area": "南区", "滑落": south_slip, "碰撞": south_hit},
            {"area": "西区", "滑落": 0, "碰撞": west_hit},
        ]

    def test_version1_uses_first_two_jia_and_first_yi(self):
        source = self._make([self.jia[:2], self.yi[:1]])

        self.assertEqual(
            source.crosstab(), self._expected(3, 0, 0, 2, 0)
        )
        self.assertEqual(source.row_subtotals(), {"北区": 3, "南区": 2, "西区": 0})
        self.assertEqual(source.column_subtotals(), {"滑落": 3, "碰撞": 2})
        self.assertEqual(source.grand_total(), 5)
        self.assertEqual(source.sources(), [(0, 0), (0, 1), (1, 0)])
        self.assertEqual(source.latest("A")["revision"], 1)

    def test_version2_applies_revision_and_ignores_stale_and_duplicate(self):
        source = self._make([self.jia[:3], self.yi[:3]])

        # A moved to 南区/碰撞 (4) and B stays at 南区/碰撞 (2) -> 6.
        self.assertEqual(source.crosstab(), self._expected(0, 0, 0, 6, 0))
        self.assertEqual(source.column_subtotals(), {"滑落": 0, "碰撞": 6})
        # The identical re-send of A/3 occupies another position but the value
        # is only counted once; the stale A/2 is received but not applied.
        self.assertEqual(
            source.sources(),
            [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)],
        )
        self.assertIn(("A", 2), source.getstate().received_revisions())
        self.assertEqual(source.latest("A")["revision"], 3)
        self.assertEqual(source.latest("A")["count"], 4)

    def test_reopen_reproduces_the_original_version_one(self):
        published = self._make([self.jia[:3], self.yi[:3]])
        published.crosstab()

        reopened_state = published.reopen([1, 0])
        reopened_table = reopened_state.tabulate(
            "area",
            "type",
            rowdomain=self.ROW_DOMAIN,
            coldomain=self.COL_DOMAIN,
            sortrows=True,
            sortcolumns=True,
        )
        self.assertEqual(reopened_table, self._expected(3, 0, 0, 2, 0))
        self.assertEqual(reopened_state.sources(), [(0, 0), (0, 1), (1, 0)])
        self.assertEqual(reopened_state.latest("A")["revision"], 1)
        self.assertEqual(reopened_state.latest("B")["revision"], 1)

        # A cutoff of None is a full snapshot of the current version.
        snapshot = published.reopen()
        self.assertEqual(
            snapshot.tabulate(
                "area",
                "type",
                rowdomain=self.ROW_DOMAIN,
                coldomain=self.COL_DOMAIN,
                sortrows=True,
                sortcolumns=True,
            ),
            self._expected(0, 0, 0, 6, 0),
        )

    def test_version3_revocation_and_stale_resend(self):
        previous = self._make([self.jia[:3], self.yi[:3]])
        previous.crosstab()
        source = self._make(
            [self.jia[:3], self.yi[:5]], state=previous.getstate().copy()
        )

        # B is revoked by revision 2; the later re-send of B/1 must not restore it.
        self.assertEqual(source.crosstab(), self._expected(0, 0, 0, 4, 0))
        self.assertEqual(source.column_subtotals(), {"滑落": 0, "碰撞": 4})
        self.assertTrue(source.latest("B")["revoked"])
        self.assertEqual(source.latest("B")["revision"], 2)
        self.assertEqual(
            source.sources()[-2:],
            [(1, 3), (1, 4)],
        )

    def test_resume_from_saved_state_matches_continuous_run(self):
        # Interrupt version 2 after 乙端's 2nd record and save progress.
        interrupted = self._make([self.jia[:3], self.yi[:2]])
        interrupted.crosstab()
        saved = pickle.dumps(interrupted.getstate())

        # Resume: the saved positions are re-read but not counted again.
        resumed = self._make(
            [self.jia[:3], self.yi[:3]], state=pickle.loads(saved)
        )
        continuous = self._make([self.jia[:3], self.yi[:3]])

        self.assertEqual(resumed.crosstab(), continuous.crosstab())
        self.assertEqual(resumed.sources(), continuous.sources())
        self.assertEqual(resumed.row_subtotals(), continuous.row_subtotals())
        self.assertEqual(resumed.column_subtotals(), continuous.column_subtotals())
        self.assertEqual(
            resumed.getstate().received_revisions(),
            continuous.getstate().received_revisions(),
        )
        # Re-reading 乙端 positions 0 and 1 added no extra positions.
        self.assertEqual(len(resumed.sources()), 6)

    def test_conflicting_redelivery_keeps_published_result_and_locations(self):
        version_three = self._make([self.jia[:3], self.yi[:5]])
        version_three.crosstab()

        # A 6th 乙端 record re-delivers A/3 but reports 7 instead of 4.
        yi_six = self.yi + [self._record("A", 3, "南区", "碰撞", 7)]
        source = self._make(
            [self.jia[:3], yi_six], state=version_three.getstate().copy()
        )

        # The previously published result is retained and 7 is not emitted.
        self.assertEqual(source.crosstab(), self._expected(0, 0, 0, 4, 0))
        conflicts = source.conflicts()
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["incident"], "A")
        self.assertEqual(conflicts[0]["revision"], 3)
        self.assertEqual(conflicts[0]["existing_location"], (0, 2))
        self.assertEqual(conflicts[0]["location"], (1, 5))
        for row in source.crosstab():
            self.assertNotIn(7, row.values())

    def test_fixed_domain_keeps_empty_and_confirmed_zero_cells(self):
        source = self._make([self.jia[:3], self.yi[:3]])
        table = {row["area"]: row for row in source.crosstab()}

        # 北区/碰撞 has no source and 西区/碰撞 is a confirmed zero; both stay 0.
        self.assertEqual(table["北区"]["碰撞"], 0)
        self.assertEqual(table["北区"]["滑落"], 0)
        self.assertEqual(table["西区"]["碰撞"], 0)
        self.assertEqual(set(table), set(self.ROW_DOMAIN))

    def test_single_plain_input_source_still_supported(self):
        rows = [
            self._record("X", 1, "北区", "滑落", 1),
            self._record("Y", 1, "南区", "碰撞", 2),
        ]
        source = RevisioningCrossTabbingSource(
            rows,
            rowvaluesatt="area",
            colvaluesatt="type",
            values="count",
            idatt="incident",
            revisionatt="revision",
            sortrows=True,
            sortcolumns=True,
        )
        self.assertEqual(
            list(source),
            [
                {"area": "北区", "滑落": 1, "碰撞": 0},
                {"area": "南区", "滑落": 0, "碰撞": 2},
            ],
        )

    def test_standard_crosstab_source_remains_available(self):
        rows = [
            {"area": "北区", "type": "滑落", "count": 3},
            {"area": "北区", "type": "滑落", "count": 2},
            {"area": "南区", "type": "碰撞", "count": 4},
        ]
        source = CrossTabbingSource(
            rows,
            rowvaluesatt="area",
            colvaluesatt="type",
            values="count",
            sortrows=True,
        )
        table = {row["area"]: row for row in source}
        self.assertEqual(table["北区"]["滑落"], 5)
        self.assertEqual(table["南区"]["碰撞"], 4)

    def test_state_is_pickleable(self):
        source = self._make([self.jia[:3], self.yi[:3]])
        source.crosstab()
        restored = pickle.loads(pickle.dumps(source.getstate()))
        self.assertIsInstance(restored, CrosstabState)
        self.assertEqual(restored.sources(), source.sources())
        self.assertEqual(restored.latest("A")["revision"], 3)
