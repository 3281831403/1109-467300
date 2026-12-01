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

import unittest
import warnings

import pygrametl
import pygrametl.drawntabletesting as dtt
from tests import utilities


# Examples are from docs/examples/testing.rst
class TableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        utilities.ensure_default_connection_wrapper()
        cls.initial = dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text            | genre:text |
        | ------------ | --------------------- | ---------- |
        | 1            | Unknown               | Unknown    |
        | 2            | Nineteen Eighty-Four  | Novel      |
        | 3            | Calvin and Hobbes One | Comic      |
        | 4            | Calvin and Hobbes Two | Comic      |
        | 5            | The Silver Spoon      | Cookbook   |
        """,
        )

    def setUp(self):
        utilities.ensure_default_connection_wrapper()

    @classmethod
    def tearDownClass(cls):
        utilities.close_default_connection_wrapper()

    def test_init_correct(self):
        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text (unique)   | genre:text (not null) |
        | ------------ | --------------------- | --------------------- |
        | 1            | Unknown               | Unknown               |
        | 2            | Nineteen Eighty-Four  | Novel                 |
        | 3            | Calvin and Hobbes One | Comic                 |
        | 4            | Calvin and Hobbes Two | Comic                 |
        | 5            | The Silver Spoon      | Cookbook              |
        """,
        )

    def test_init_unknown_incorrect(self):
        # Unknown constraints
        with self.assertRaises(ValueError):
            dtt.Table(
                "book",
                """
            | bid:int (pk) | title:text (unique)   | genre:text (notnull) |
            | ------------ | --------------------- | -------------------- |
            | 1            | Unknown               | Unknown              |
            | 2            | Nineteen Eighty-Four  | Novel                |
            | 3            | Calvin and Hobbes One | Comic                |
            | 4            | Calvin and Hobbes Two | Comic                |
            | 5            | The Silver Spoon      | Cookbook             |
            """,
            )

        # Missing : between name and type
        with self.assertRaises(ValueError):
            dtt.Table(
                "book",
                """
            | bid int (pk) | title text (unique)   | genre text (not null) |
            | ------------ | --------------------- | --------------------- |
            | 1            | Unknown               | Unknown               |
            | 2            | Nineteen Eighty-Four  | Novel                 |
            | 3            | Calvin and Hobbes One | Comic                 |
            | 4            | Calvin and Hobbes Two | Comic                 |
            | 5            | The Silver Spoon      | Cookbook              |
            """,
            )

    def test_ensure_and_foreign_key(self):
        dtt.Table(
            "genre",
            """
        | bid:int (pk) | genre:text |
        | ------------ | ---------- |
        | 1            | Unknown    |
        | 2            | Novel      |
        | 3            | Comic      |
        | 4            | Cookbook   |
        """,
        ).ensure()

        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text             | gid:int (fk genre(bid)) |
        | ------------ | ---------------------- | ------------------------ |
        | 1            | Unknown                | 1                        |
        | 2            | Nineteen Eighty-Four   | 2                        |
        | 3            | Calvin and Hobbes One  | 3                        |
        | 4            | Calvin and Hobbes Two  | 3                        |
        | 5            | The Silver Spoon       | 4                        |
        """,
        ).ensure()

    def test_key(self):
        self.assertEqual(self.initial.key(), "bid")

    def test_getsqltocreate(self):
        self.assertEqual(
            self.initial.getSQLToCreate(),
            "CREATE TABLE book(bid int, title text, genre text, PRIMARY KEY (bid))",
        )

    def test_getsqltoinsert(self):
        self.assertEqual(
            self.initial.getSQLToInsert(),
            (
                "INSERT INTO book(bid, title, genre) VALUES"
                "(1, 'Unknown', 'Unknown'), "
                "(2, 'Nineteen Eighty-Four', 'Novel'), "
                "(3, 'Calvin and Hobbes One', 'Comic'), "
                "(4, 'Calvin and Hobbes Two', 'Comic'), "
                "(5, 'The Silver Spoon', 'Cookbook')"
            ),
        )

    def test_assert_equal(self):
        book = self.initial
        book.ensure()
        book.assertEqual()

    def test_assert_not_equal(self):
        book = self.initial
        book.ensure()
        with self.assertRaises(AssertionError):
            (book + "| 6 | Metro 2033 | Novel |").assertEqual()

    def test_assert_disjoint(self):
        self.initial.ensure()
        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text            | genre:text |
        | ------------ | --------------------- | ---------- |
        | 1            | None                  | None       |
        """,
        ).assertDisjoint()

    def test_assert_not_disjoint(self):
        book = self.initial
        book.ensure()
        with self.assertRaises(AssertionError):
            book.assertDisjoint()

    def test_assert_subset(self):
        self.initial.ensure()
        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text            | genre:text |
        | ------------ | --------------------- | ---------- |
        | 1            | Unknown               | Unknown    |
        """,
        ).assertSubset()

    def test_assert_not_subset(self):
        book = self.initial
        book.ensure()
        with self.assertRaises(AssertionError):
            (book + "| 6 | Metro 2033 | Novel |").assertSubset()

    def test_create_reset_ensure_clear_drop(self):
        connection_wrapper = pygrametl.getdefaulttargetconnection()
        with self.assertRaises(Exception):
            connection_wrapper.execute("SELECT * FROM " + self.initial.name)

        self.initial.create()
        connection_wrapper.execute("SELECT * FROM " + self.initial.name)
        self.assertEqual(len(list(connection_wrapper.fetchalltuples())), 0)

        self.initial.reset()
        connection_wrapper.execute("SELECT * FROM " + self.initial.name)
        self.assertEqual(len(list(connection_wrapper.fetchalltuples())), 5)

        self.initial.ensure()
        connection_wrapper.execute("SELECT * FROM " + self.initial.name)
        self.assertEqual(len(list(connection_wrapper.fetchalltuples())), 5)

        self.initial.clear()
        with self.assertRaises(Exception):
            connection_wrapper.execute("SELECT * FROM " + self.initial.name)

        self.initial.create()
        with self.assertRaises(AssertionError):
            self.initial.ensure()

        self.initial.drop()
        with self.assertRaises(Exception):
            connection_wrapper.execute("SELECT * FROM " + self.initial.name)

    def test_add_update_and_additions(self):
        book = self.initial
        book_added = book + "| 6 | Metro 2033 | Novel |" + "| 7 | Metro 2034 | Novel |"
        book_updated = book_added.update(0, "| -1 | Unknown | Unknown |")
        book_expected = [
            {"bid": -1, "title": "Unknown", "genre": "Unknown"},
            {"bid": 6, "title": "Metro 2033", "genre": "Novel"},
            {"bid": 7, "title": "Metro 2034", "genre": "Novel"},
        ]
        self.assertEqual(book_expected, book_updated.additions(withKey=True))

    def test_variables_and_foreign_keys_correct(self):
        dtt.Table(
            "genre",
            """
        | gid:int (pk) | genre:text |
        | ------------ | ---------- |
        | 1            | Novel      |
        | 2            | Comic      |
        """,
        ).ensure()

        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text             | gid:int (fk genre(gid))  |
        | ------------ | ---------------------- | ------------------------ |
        | 1            | Nineteen Eighty-Four   | 1                        |
        | 2            | Calvin and Hobbes One  | 2                        |
        | 3            | Calvin and Hobbes Two  | 2                        |
        """,
        ).ensure()

        dtt.Table(
            "genre",
            """
        | gid:int (pk)  | genre:text |
        | ------------- | ---------- |
        | $1            | Novel      |
        | $2            | Comic      |
        """,
        ).assertEqual()

        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text             | gid:int (fk genre(gid)) |
        | ------------ | ---------------------- | ----------------------- |
        | 1            | Nineteen Eighty-Four   | $1                      |
        | 2            | Calvin and Hobbes One  | $2                      |
        | 3            | Calvin and Hobbes Two  | $2                      |
        """,
        ).assertEqual()

    def test_variables_and_foreign_keys_wrong(self):
        dtt.Table(
            "genre",
            """
        | gid:int (pk) | genre:text |
        | ------------ | ---------- |
        | 1            | Novel      |
        | 2            | Comic      |
        """,
        ).ensure()

        dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text             | gid:int (fk genre(gid))  |
        | ------------ | ---------------------- | ------------------------ |
        | 1            | Nineteen Eighty-Four   | 2                        |
        | 2            | Calvin and Hobbes One  | 1                        |
        | 3            | Calvin and Hobbes Two  | 1                        |
        """,
        ).ensure()

        dtt.Table(
            "genre",
            """
        | gid:int (pk)  | genre:text |
        | ------------- | ---------- |
        | $1            | Novel      |
        | $2            | Comic      |
        """,
        ).assertEqual()

        book = dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text             | gid:int (fk genre(gid)) |
        | ------------ | ---------------------- | ----------------------- |
        | 1            | Nineteen Eighty-Four   | $1                      |
        | 2            | Calvin and Hobbes One  | $2                      |
        | 3            | Calvin and Hobbes Two  | $2                      |
        """,
        )

        with self.assertRaises(AssertionError):
            book.assertEqual()

    def test_variables_underscore(self):
        dtt.Table(
            "address",
            """
        | aid:int (pk) | dept:text | location:text           | validfrom:date | validto:date |
        | ------------ | --------- | ----------------------- | -------------- | ------------ |
        | NULL         | CS        | Fredrik Bajers Vej 7    | 1990-01-01     | 2000-01-01   |
        | NULL         | CS        | Selma Lagerløfs Vej 300 | 2000-01-01     | NULL         |
        """,
        ).ensure()

        dtt.Table(
            "address",
            """
        | aid:int (pk) | dept:text | location:text           | validfrom:date | validto:date  |
        | ------------ | --------- | ----------------------- | -------------- | ------------- |
        | $_           | CS        | Fredrik Bajers Vej 7    | 1990-01-01     | $3            |
        | $_           | CS        | Selma Lagerløfs Vej 300 | $3             | NULL          |
        """,
        ).assertEqual()

    def test_variables_underscore_not_null(self):
        dtt.Table(
            "address",
            """
        | aid:int (pk) | dept:text | location:text           | validfrom:date | validto:date |
        | ------------ | --------- | ----------------------- | -------------- | ------------ |
        | NULL         | CS        | Fredrik Bajers Vej 7    | 1990-01-01     | 2000-01-01   |
        | NULL         | CS        | Selma Lagerløfs Vej 300 | 2000-01-01     | NULL         |
        """,
        ).ensure()

        address = dtt.Table(
            "address",
            """
        | aid:int (pk) | dept:text | location:text           | validfrom:date | validto:date  |
        | ------------ | --------- | ----------------------- | -------------- | ------------- |
        | $_!          | CS        | Fredrik Bajers Vej 7    | 1990-01-01     | $4            |
        | $_!          | CS        | Selma Lagerløfs Vej 300 | $4             | NULL          |
        """,
        )

        with self.assertRaises(AssertionError):
            address.assertEqual()


# A batch primary key is generated per run and several batches may share the
# same description, so variables must be solved jointly across the tables
class CrossTableVariablesTest(unittest.TestCase):
    def setUp(self):
        utilities.ensure_default_connection_wrapper()
        cw = pygrametl.getdefaulttargetconnection()
        for name in ("batch", "attachment", "tag"):
            cw.execute("DROP TABLE IF EXISTS " + name)
        cw.execute("CREATE TABLE batch(bid int primary key, description text)")
        cw.execute("CREATE TABLE attachment(aid int primary key, bid int, kind text)")
        cw.execute("CREATE TABLE tag(tid int primary key, bid int, label text)")

    def tearDown(self):
        dtt.Table.clear()

    def _load(self, review_bid):
        cw = pygrametl.getdefaulttargetconnection()
        cw.execute("INSERT INTO batch VALUES (12, 'A'), (17, 'A')")
        cw.execute(
            "INSERT INTO attachment VALUES "
            "(1, 12, 'invoice'), (2, 12, 'photo'), (3, 17, 'invoice')"
        )
        cw.execute("INSERT INTO tag VALUES (1, %d, 'reviewed')" % review_bid)
        cw.commit()

    def _tables(self):
        batch = dtt.Table(
            "batch",
            """
        | bid:int (pk) | description:text |
        | ------------ | ---------------- |
        | $x           | A                |
        | $y           | A                |
        """,
        )
        attachment = dtt.Table(
            "attachment",
            """
        | aid:int (pk) | bid:int | kind:text |
        | ------------ | ------- | --------- |
        | $_           | $x      | invoice   |
        | $_           | $x      | photo     |
        | $_           | $y      | invoice   |
        """,
        )
        tag = dtt.Table(
            "tag",
            """
        | tid:int (pk) | bid:int | label:text |
        | ------------ | ------- | ---------- |
        | $_           | $y      | reviewed   |
        """,
        )
        return batch, attachment, tag

    def test_variables_resolved_together_across_tables(self):
        self._load(17)
        batch, attachment, tag = self._tables()

        with warnings.catch_warnings(record=True) as caught, dtt.VariableSet.group():
            warnings.simplefilter("always")
            self.assertTrue(batch.assertEqual())
            self.assertTrue(attachment.assertEqual())
            self.assertTrue(tag.assertEqual())

        # The details pin $x to 12 and $y to 17 without any ambiguity
        self.assertEqual([], caught)
        values = {variable.name: variable.value for variable in batch._variables}
        self.assertEqual({"x": 12, "y": 17}, values)

    def test_detail_tables_block_every_assignment_together(self):
        # reviewed is wrongly on batch 12 instead of 17
        self._load(12)
        batch, attachment, tag = self._tables()

        with self.assertRaises(AssertionError) as context:
            with dtt.VariableSet.group():
                batch.assertEqual()
                attachment.assertEqual()
                tag.assertEqual()

        message = str(context.exception)
        # The two detail tables must each explain why one assignment fails
        self.assertIn("attachment", message)
        self.assertIn("tag", message)
        self.assertIn("$x = 12", message)
        self.assertIn("$x = 17", message)

    def test_swappable_variables_report_the_ambiguity(self):
        cw = pygrametl.getdefaulttargetconnection()
        # Batches 12 and 17 are indistinguishable while 30 is determined
        cw.execute("INSERT INTO batch VALUES (12, 'A'), (17, 'A'), (30, 'B')")
        cw.execute(
            "INSERT INTO attachment VALUES "
            "(1, 12, 'invoice'), (3, 17, 'invoice'), (9, 30, 'invoice')"
        )
        cw.commit()

        batch = dtt.Table(
            "batch",
            """
        | bid:int (pk) | description:text |
        | ------------ | ---------------- |
        | $x           | A                |
        | $y           | A                |
        | $z           | B                |
        """,
        )
        attachment = dtt.Table(
            "attachment",
            """
        | aid:int (pk) | bid:int | kind:text |
        | ------------ | ------- | --------- |
        | $_           | $x      | invoice   |
        | $_           | $y      | invoice   |
        | $_           | $z      | invoice   |
        """,
        )

        with warnings.catch_warnings(record=True) as caught, dtt.VariableSet.group():
            warnings.simplefilter("always")
            batch.assertEqual()
            attachment.assertEqual()

        self.assertEqual(1, len(caught))
        self.assertEqual(dtt.AmbiguousVariablesWarning, caught[0].category)
        message = str(caught[0].message)
        self.assertIn("$x", message)
        self.assertIn("$y", message)
        self.assertIn("12", message)
        self.assertIn("17", message)

        values = {variable.name: variable.value for variable in batch._variables}
        self.assertEqual(30, values["z"])
        self.assertNotEqual(values["x"], values["y"])
        self.assertEqual({12, 17}, {values["x"], values["y"]})

    def test_different_variables_must_denote_different_values(self):
        cw = pygrametl.getdefaulttargetconnection()
        cw.execute("INSERT INTO batch VALUES (12, 'A'), (17, 'A')")
        # Only batch 12 has attachments although both variables need one
        cw.execute(
            "INSERT INTO attachment VALUES (1, 12, 'invoice'), (2, 12, 'photo')"
        )
        cw.commit()

        batch = dtt.Table(
            "batch",
            """
        | bid:int (pk) | description:text |
        | ------------ | ---------------- |
        | $x           | A                |
        | $y           | A                |
        """,
        )
        attachment = dtt.Table(
            "attachment",
            """
        | aid:int (pk) | bid:int | kind:text |
        | ------------ | ------- | --------- |
        | $_           | $x      | invoice   |
        | $_           | $y      | photo     |
        """,
        )

        with self.assertRaises(AssertionError):
            with dtt.VariableSet.group():
                batch.assertSubset()
                attachment.assertEqual()


# The tests are from docs/examples/testing.rst
def executeETLFlow(cw, row):
    if row["bid"] == 5:
        cw.execute(
            "INSERT INTO book (bid, title, genre) VALUES("
            + (
                ",".join(
                    "'" + x + "'" if type(x) is str else str(x)
                    for x in list(row.values())
                )
            )
            + ")"
        )


class BookStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        utilities.ensure_default_connection_wrapper()
        cls.initial = dtt.Table(
            "book",
            """
        | bid:int (pk) | title:text            | genre:text |
        | ------------ | --------------------- | ---------- |
        | 1            | Unknown               | Unknown    |
        | 2            | Nineteen Eighty-Four  | Novel      |
        | 3            | Calvin and Hobbes One | Comic      |
        | 4            | The Silver Spoon      | Cookbook   |
        """,
        )

    def setUp(self):
        utilities.ensure_default_connection_wrapper()
        self.initial.reset()

    @classmethod
    def tearDownClass(cls):
        utilities.close_default_connection_wrapper()

    def test_insertNew(self):
        expected = self.initial + "| 5 | Calvin and Hobbes Two | Comic |"
        newrow = expected.additions(withKey=True)[0]
        executeETLFlow(pygrametl.getdefaulttargetconnection(), newrow)
        expected.assertEqual()

    def test_insertExisting(self):
        newrow = {"bid": 6, "book": "Calvin and Hobbes One", "genre": "Comic"}
        executeETLFlow(pygrametl.getdefaulttargetconnection(), newrow)
        self.initial.assertEqual()
