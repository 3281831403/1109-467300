"""This module contains classes and functions for defining preconditions and
postconditions for database state. The conditions can be used in unit tests
to efficiently evaluate the expected database state.
"""

# Copyright (c) 2021-2023, Aalborg University (pygrametl@cs.aau.dk)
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

import collections
import copy
import sqlite3
import warnings

import pygrametl

__all__ = [
    "Table",
    "VariableSet",
    "AmbiguousVariablesWarning",
    "connectionwrapper",
]


def connectionwrapper(connection=None):
    """Create a new connection wrapper for use with unit tests.

    Arguments:

    - connection: A PEP249 connection to use. If None (the default),
      a connection to a temporary SQLite in-memory database is created.
    """
    if not connection:
        connection = sqlite3.connect(":memory:")
        connection.execute("PRAGMA foreign_keys = ON;")
    # If the wrapper is not the default tests implicitly use two wrappers
    cw = pygrametl.ConnectionWrapper(connection)
    cw.setasdefault()
    return cw


class Table(object):
    """A class representing a concrete database table.

    Note that the asserts assume that the Table instance and the database
    table do not have duplicate rows, if they do the asserts raise an error.
    """

    __createdTables = collections.OrderedDict()

    def __init__(
        self,
        name,
        table,
        nullsubst="NULL",
        variableprefix="$",
        loadFrom=None,
        testconnection=None,
    ):
        """Arguments:

        - name: the name of the table in the database.
        - table: the contents of the table as an ASCII drawing.
        - nullsubst: a string that represents NULL in the drawn table.
        - variableprefix: a string all variables must have as a prefix.
        - loadFrom: additional rows to be loaded as a path to a file that
          continues the table argument or as an iterable producing dicts.
        - testconnection: The connection wrapper to use for the unit tests.
          If None pygrametl's current default connection wrapper is used.
        """
        # If a ConnectionWrapper is not provided the default wrapper is used
        if testconnection is None:
            testconnection = pygrametl.getdefaulttargetconnection()
            if testconnection is None:
                raise ValueError("No target connection available")
        self.__testconnection = testconnection

        # If a file to load rows from is provided its content is a continuation
        # of the drawn table, so users control how to split the drawn table
        if type(loadFrom) is str:
            with open(loadFrom, "r") as f:
                if not table.endswith("\n"):
                    table += "\n"
                table += f.read()

        # To simplify parsing the table is split and whitespace is ignored
        lines = table.strip().splitlines()

        # Simple verification of the tables structure
        delim = ["-", "|", " "]
        if (
            "|" not in table
            or ":" not in lines[0]
            or (len(lines) > 1 and not all(ch in delim for ch in lines[1]))
            or all(len(lines[0]) != len(line) for line in lines)
        ):
            table = "\n".join(line.strip() for line in table.split("\n"))
            raise ValueError("Malformed table\n{}".format(table))

        # Mapping of database types to Python types
        self.__casts = {
            "smallint": int,
            "int": int,
            "integer": int,
            "bigint": int,
            "decimal": int,
            "numeric": int,
            "real": float,
            "double precision": float,
            "char": str,
            "varchar": str,
            "text": str,
            "date": str,
            "timestamp": str,
        }

        # References to the variables are stored so they can be iterated over
        self.__variables = []

        # The header is parsed separately to extract the column names and types
        self.name = name
        self.__nullsubst = nullsubst
        self.__prefix = variableprefix
        (
            self.__keyrefs,
            self.attributes,
            self.__types,
            self.__localConstraints,
            self.__globalConstraints,
        ) = self.__header(lines[0])
        self.__columns = self.__keyrefs + self.attributes
        self.__rows = []
        for line in lines[2:]:
            self.__rows.append(self.__row(line, True))

        # External rows from data sources are parsed to catch errors
        if loadFrom and type(loadFrom) is not str:
            for row in loadFrom:
                parsed = []
                for index, key in enumerate(self.__columns):
                    parsed.append(self.__parse(index, row[key], True))
                self.__rows.append(tuple(parsed))

        # The indexes of updated rows are stored so they can be returned
        self.__additions = set()

    # Public methods
    def __str__(self):
        """Return a string version of the table in the input format."""
        return self.__table2str(self.__rows, False, indention=0)

    def __len__(self):
        """Return the number rows in the table."""
        return len(self.__rows)

    def __iter__(self):
        """Return an iterator of the rows as dicts."""
        return (dict(zip(self.__columns, row)) for row in self.__rows)

    def __getitem__(self, index):
        """Return the row at the given index as a dict.

        Arguments:

        - index: the index of the row to be updated.
        """
        return dict(zip(self.__columns, self.__rows[index]))

    def __add__(self, lines):
        """Create a new instance with the new rows provide appended.

        Arguments:

        - lines: a string representation of the rows to be added.
        """
        table = self.__copy()
        nextRow = len(self.__rows)

        # Ensure that the line is split despite the user not adding newlines
        lines = lines.replace("||", "|\n|")
        for index, line in enumerate(lines.split("\n")):
            row = table.__row(line, True)
            table.__rows.append(row)
            table.__additions.add(nextRow + index)
        return table

    def key(self):
        """Return the primary key.

        For a simple primary key, the name is returned. For a composite
        primary key, all names are returned in a tuple.
        """
        if not self.__keyrefs:
            raise ValueError("No primary key specified in this drawn table")

        if len(self.__keyrefs) == 1:
            return self.__keyrefs[0]
        else:
            return tuple(self.__keyrefs)

    def getSQLToCreate(self):
        """Return a string of SQL that creates the table."""
        sql = "CREATE TABLE {}(".format(self.name) + ", ".join(
            [
                n + " " + t + c
                for n, t, c in zip(
                    self.__columns, self.__types, self.__localConstraints
                )
            ]
        )

        # Add global constraints
        sql += ")" if not self.__globalConstraints else self.__globalConstraints
        return sql

    def getSQLToInsert(self):
        """Return a string of SQL that inserts all rows into the table."""
        if self.__variables:
            raise ValueError(self.name + " contains variables")

        if not self.__rows:
            raise ValueError("No rows are specified in this drawn table")

        return "INSERT INTO {}({}) VALUES".format(
            self.name, ", ".join(self.__columns)
        ) + ", ".join(map(self.__tuple2str, self.__rows))

    def assertEqual(self, verbose=True):
        """Return a Boolean indicating if the rows in this object and the rows
        in the database table match. If verbose=True an AssertionError is
        also raised if the rows don't match.

        Arguments:

        - verbose: if True an ASCII representation of the rows violating the
          assertion is printed as part of the AssertionError.
        """
        return self.__compareAndMaybeRaise(
            self.name + "'s rows differ from the rows in the database.",
            lambda rowSet, dbSet: rowSet == dbSet,
            lambda rowSet, dbSet: rowSet - dbSet,
            lambda rowSet, dbSet: dbSet - rowSet,
            True,
            verbose,
            "equal",
        )

    def assertDisjoint(self, verbose=True):
        """Return a Boolean indicating if none of the rows in this object occur
        in the database table. If verbose=True an AssertionError is also
        raised if the row sets are not disjoint.

        Arguments:

        - verbose: if True an ASCII representation of the rows violating the
          assertion is printed as part of the AssertionError.
        """
        return self.__compareAndMaybeRaise(
            self.name + " and the database contain equivalent rows.",
            lambda rowSet, dbSet: len(rowSet & dbSet) == 0,
            lambda rowSet, dbSet: [],
            lambda rowSet, dbSet: rowSet & dbSet,
            True,
            verbose,
            "disjoint",
        )

    def assertSubset(self, verbose=True):
        """Return a Boolean stating if the rows in this object are a subset of
        those in the database table. If verbose=True an AssertionError is
        also raised if the rows are not a subset of those in the database
        table.

        Arguments:

        - verbose: if True an ASCII representation of the rows violating the
          assertion is printed as part of the AssertionError.
        """
        return self.__compareAndMaybeRaise(
            self.name + "'s rows are not a subset of the database's rows",
            lambda rowSet, dbSet: rowSet <= dbSet,
            lambda rowSet, dbSet: rowSet - dbSet,
            lambda rowSet, dbSet: [],
            True,
            verbose,
            "subset",
        )

    def create(self):
        """Create the table if it does not exist without adding any rows."""
        self.__testconnection.execute(self.getSQLToCreate())
        self.__testconnection.commit()
        type(self).__createdTables[self.name] = self

    @classmethod
    def clear(cls):
        """Drop all tables and variables without checking their contents."""
        # The latest table is dropped first as other tables cannot refer to it
        for name, table in reversed(cls.__createdTables.items()):
            try:
                # A table might not use the default connection wrapper
                table.__testconnection.execute("DROP TABLE " + name)
                table.__testconnection.commit()
            except Exception:
                # The exception raised for a missing table is driver dependent
                pass

        cls.__createdTables.clear()
        VariableSet.reset()

    def reset(self):
        """Forcefully create a new table and add the provided rows."""
        try:
            self.drop()
        except Exception:
            # The exception raised for a missing table depends on the driver
            pass
        self.ensure()

    def ensure(self):
        """Create the table if it does not exist, otherwise verify the rows.

        If the table does exist but does not contain the expected set of
        rows an exception is raised to prevent overriding existing data.
        """
        if self.__variables:
            raise ValueError(self.name + " contains variables")

        # Use a hack to check if the table is available in portable manner
        try:
            self.__testconnection.execute("SELECT 1 FROM " + self.name)
        except Exception:
            # The exception raised for a missing table depends on the driver
            self.__testconnection.rollback()
            self.create()

            # If the table was drawn without any rows there are none to add
            if self.__rows:
                self.__testconnection.execute(self.getSQLToInsert())
                self.__testconnection.commit()
            return

        # If the table exists and contain the correct rows we just use it as is
        if not self.assertEqual(verbose=False):
            raise ValueError(self.name + " contains other rows")

    def update(self, index, line):
        """Create a new instance with the row specified by the index
        updated with the values included in the provided line.

        Arguments:

        - index: the index of the row to be updated.
        - line: an ASCII representation of the new values.
        """
        if index < len(self.__rows):
            table = self.__copy()
            newRow = table.__row(line, False)
            newRow = tuple(
                tp[1] if tp[1] else tp[0] for tp in zip(self.__rows[index], newRow)
            )
            table.__rows[index] = newRow
            table.__additions.add(index)
            return table
        raise ValueError(
            "{} index out of bounds {} > {}".format(self.name, index, len(self.__rows))
        )

    def additions(self, withKey=False):
        """Return all rows added or updated since the original drawn table.

        Arguments:

        - withKey: if True the primary keys are included in the rows.
        """
        if withKey:
            return [dict(zip(self.__columns, self.__rows[i])) for i in self.__additions]
        else:
            return [
                dict(
                    zip(
                        self.attributes,
                        self.__rows[i][len(self.__keyrefs) :],
                    )
                )
                for i in self.__additions
            ]

    def drop(self):
        """Drop the table in the database without checking the contents."""
        if self.name in type(self).__createdTables:
            self.__testconnection.execute("DROP TABLE " + self.name)
            self.__testconnection.commit()
            del type(self).__createdTables[self.name]
        else:
            raise ValueError(self.name + " is not created by a Table instance")

    # Private Methods
    def __header(self, line):
        """Parse the header of the drawn table."""
        keyrefs = []
        attributes = []
        types = []
        localConstraints = []
        globalConstraints = []
        afterKeyrefs = False
        for cs in [c.strip() for c in line.split("|") if c]:
            column = cs.split(":")
            if len(column) != 2:
                raise ValueError("Malformed column definition: " + cs)
            name = column[0].strip()
            primaryKey = False

            # Constraints are parsed first so primary keys can be extracted
            columnConstraints = []
            startOfConstraints = column[1].find("(")
            if startOfConstraints > -1:
                line = column[1][startOfConstraints + 1 : -1]
                for constraint in line.split(","):
                    constraint = constraint.strip().lower()
                    if constraint == "pk":
                        primaryKey = True
                    elif constraint == "unique":
                        columnConstraints.append("UNIQUE")
                    elif constraint == "not null":
                        columnConstraints.append("NOT NULL")
                    elif constraint.startswith("fk "):
                        reference = constraint.split(" ", 1)[1]
                        globalConstraints.append(
                            "FOREIGN KEY (" + name + ") REFERENCES " + reference
                        )
                    else:
                        raise ValueError(
                            "Unknown constraint in {} for {}: {}".format(
                                self.name, name, constraint
                            )
                        )
                column[1] = column[1][:startOfConstraints]
            localConstraints.append(" ".join(columnConstraints))

            # Primary keys must be listed in order and before other attributes
            if primaryKey:
                keyrefs.append(name)
                if afterKeyrefs:
                    raise ValueError("Primary key after other attributes: {}" + line)
            else:
                attributes.append(name)
                afterKeyrefs = True
            types.append(column[1].strip())

        # Formats both types of constraints for use with generated SQL
        localConstraints = [" " + c if c else c for c in localConstraints]
        if keyrefs:
            globalConstraints.insert(0, "PRIMARY KEY (" + ", ".join(keyrefs) + ")")
            globalConstraints = ", " + ", ".join(globalConstraints) + ")"
        return (
            keyrefs,
            attributes,
            types,
            localConstraints,
            globalConstraints,
        )

    def __row(self, line, castempty):
        """Parse a row in the drawn table.

        Casting of missing values can be toggled so this method
        can parse both full rows, new rows, and rows with updates.
        """
        result = []
        values = line.strip().split("|")[1:-1]
        for index, value in enumerate(values):
            result.append(self.__parse(index, value.strip(), castempty))
        return tuple(result)

    def __parse(self, index, value, castempty):
        """Parse a field in the drawn table.

        Casting of missing values can be toggled so this method
        can be used when parsing full, new, and updated rows.
        """
        if type(value) is Variable:
            self.__variables.append(value)
            return value

        if type(value) is str and value.startswith(self.__prefix):
            variable = Variable(
                value,
                self.__prefix,
                self.name,
                len(self.__rows),
                index,
                self.__columns[index],
            )
            self.__variables.append(variable)
            return variable

        baseType = self.__types[index].split("(", 1)[0].lower()
        cast = self.__casts[baseType]
        if value == self.__nullsubst:
            value = None
        elif value or castempty:
            value = cast(value)
        return value

    def __compareAndMaybeRaise(
        self,
        why,
        comparison,
        selfViolations,
        dbViolations,
        shouldRaise,
        verbose,
        assertName,
    ):
        """Compare this table to the table in the database, and raise an
        AssertionError if asked by the caller as it already has all of the
        required information.

        Arguments:

        - why: a short description of why the assertion is violated.
        - comparison: a function that takes the rows in self and the rows in
          the database as input and then computes if the assertion holds.
        - selfViolations: a function that takes the rows in self and the
          database as input and returns those in self violating the assert.
        - dbViolations: a function taking the rows in self and the database
          as input and returns those in the database violating the assert.
        - shouldRaise: if True the function raises an error if the assertion
          does not hold instead of simply returning the value False.
        - verbose: if True an ASCII representation of the rows violating the
          assertion is printed when an error is raised instead of only why.
        """
        # Tables with variables are solved together with the other tables of
        # the verification so a variable denotes the same primary key in all
        # of them, also when a single description matches several rows
        if self.__variables:
            return VariableSet.current().resolveAndAssert(
                self, why, verbose, assertName
            )

        # Sets are used for performance and to simplify having multiple asserts
        rowSet = set(self.__rows)
        if len(self.__rows) != len(rowSet):
            raise ValueError(
                "The '{}' table instance contains duplicate rows".format(self.name)
            )

        self.__testconnection.execute(
            "SELECT {} FROM {}".format(", ".join(self.__columns), self.name)
        )
        dbRows = list(self.__testconnection.fetchalltuples())  # Generator
        dbSet = set(dbRows)
        if len(dbRows) != len(dbSet):
            raise ValueError(
                "The '{}' database table contains duplicate rows".format(self.name)
            )

        success = comparison(rowSet, dbSet)
        if not success and shouldRaise:
            if not verbose:
                raise AssertionError(why)
            else:
                selfStr = self.__table2str(rowSet, False)
                dbStr = self.__table2str(dbSet, False)
                violations = (
                    list(selfViolations(rowSet, dbSet))
                    + [()]
                    + list(dbViolations(rowSet, dbSet))
                )
                vStr = self.__table2str(violations, True)
                raise AssertionError(
                    (
                        why + "\nDrawn Table:\n{}"
                        "\n\nDatabase Table:\n{}"
                        "\n\nViolations:\n{}"
                    ).format(selfStr, dbStr, vStr)
                )
        return success

    def _dbRows(self):
        """Return all rows currently in the database table as a set of tuples.

        A ValueError is raised if the database table contains duplicate rows.
        """
        self.__testconnection.execute(
            "SELECT {} FROM {}".format(", ".join(self.__columns), self.name)
        )
        dbRows = list(self.__testconnection.fetchalltuples())  # Generator
        dbSet = set(dbRows)
        if len(dbRows) != len(dbSet):
            raise ValueError(
                "The '{}' database table contains duplicate rows".format(self.name)
            )
        return dbSet

    def _substitute(self, assignment):
        """Return the drawn rows with the named variables replaced by values.

        The special variables $_ and $_! are left as variables as they do not
        denote a specific value and are handled while matching the rows.

        Arguments:

        - assignment: a mapping from variable names without the prefix to the
          values they must be assigned.
        """
        resolved = []
        for row in self.__rows:
            resolvedRow = []
            for value in row:
                if type(value) is Variable and not value.iswildcard():
                    value = assignment[value.name]
                resolvedRow.append(value)
            resolved.append(tuple(resolvedRow))
        return resolved

    def _evaluateAssignment(self, assignment, assertName):
        """Check one concrete assignment against the database table.

        Returns a tuple with a Boolean and the drawn and database rows that
        cannot be paired. Wildcard variables are matched through a bipartite
        matching so each concrete database row is used at most once.
        """
        drawnRows = self._substitute(assignment)
        if len(drawnRows) != len(set(drawnRows)):
            raise ValueError(
                "The '{}' table instance contains duplicate rows".format(self.name)
            )

        dbRows = list(self._dbRows())
        matches = {
            index: [
                dbIndex
                for dbIndex, dbRow in enumerate(dbRows)
                if self._rowMatches(drawnRow, dbRow)
            ]
            for index, drawnRow in enumerate(drawnRows)
        }
        pairing = self.__bipartiteMatch(matches)

        unmatchedDrawn = [
            drawnRows[index] for index in range(len(drawnRows)) if index not in pairing
        ]
        matchedDb = set(pairing.values())
        unmatchedDb = [
            dbRows[dbIndex]
            for dbIndex in range(len(dbRows))
            if dbIndex not in matchedDb
        ]

        if assertName == "equal":
            ok = not unmatchedDrawn and not unmatchedDb
        elif assertName == "subset":
            ok = not unmatchedDrawn
        else:  # disjoint
            ok = len(pairing) == 0
        return ok, unmatchedDrawn, unmatchedDb

    def _applyAssignment(self, assignment):
        """Bind the named variables of this table to the assigned values."""
        for variable in self.__variables:
            if not variable.iswildcard():
                variable.set(assignment[variable.name])

    @staticmethod
    def __bipartiteMatch(matches):
        """Return a mapping from drawn row indexes to database row indexes.

        Each drawn row is paired with at most one database row and vice versa.
        """
        pairing = {}

        def augment(drawnIndex, seen):
            for dbIndex in matches.get(drawnIndex, ()):
                if dbIndex in seen:
                    continue
                seen.add(dbIndex)
                if dbIndex not in pairing.values() or augment(
                    next(index for index, value in pairing.items() if value == dbIndex),
                    seen,
                ):
                    pairing[drawnIndex] = dbIndex
                    return True
            return False

        for drawnIndex in matches:
            augment(drawnIndex, set())
        return pairing

    @staticmethod
    def _rowMatches(drawnRow, dbRow):
        """Check if a drawn row matches a concrete database row.

        Concrete values must be equal. The wildcard variable $_ matches any
        value while $_! matches any value that is not NULL.
        """
        for drawnValue, dbValue in zip(drawnRow, dbRow):
            if type(drawnValue) is Variable:
                if drawnValue.name == "_":
                    continue
                if drawnValue.name == "_!":
                    if dbValue is None:
                        return False
                    continue
            if drawnValue != dbValue:
                return False
        return True

    def _candidateRows(self, drawnRow):
        """Return the database rows matching a drawn row with variables.

        Named variables are not part of the WHERE clause as their values are
        not resolved yet; the possible values are instead read from the
        candidate rows. Wildcard variables are checked after the query as
        their constraints cannot be expressed in SQL.
        """
        conditions = []
        wildcardIndexes = []
        for index, (column, value) in enumerate(zip(self.__columns, drawnRow)):
            if type(value) is Variable:
                if value.iswildcard():
                    wildcardIndexes.append(index)
            else:
                conditions.append(self.__pair2equals((column, value)))

        query = "SELECT {} FROM {}".format(", ".join(self.__columns), self.name)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        self.__testconnection.execute(query)
        dbRows = list(self.__testconnection.fetchalltuples())

        # Only the wildcard constraints remain; $_! disallows NULL while $_
        # matches any value. Named variables are unbound and ignored here.
        return [
            dbRow
            for dbRow in dbRows
            if all(
                drawnRow[index].name != "_!" or dbRow[index] is not None
                for index in wildcardIndexes
            )
        ]

    @property
    def _rows(self):
        """The parsed rows of the drawn table, including Variable cells."""
        return self.__rows

    @property
    def _variables(self):
        """The Variable instances used in this table, without duplicates."""
        variables = collections.OrderedDict()
        for variable in self.__variables:
            variables.setdefault(variable.definition, variable)
        return list(variables.values())

    @property
    def _columns(self):
        """The names of the table's primary key and attribute columns."""
        return self.__columns

    def __pair2equals(self, columnAndValue):
        """Create an SQL string that checks if a column is equal to a value."""
        if columnAndValue[1] is None:
            return columnAndValue[0] + " IS NULL"
        else:
            return columnAndValue[0] + " = '{}'".format(columnAndValue[1])

    def __table2str(self, rows, violation, indention=2):
        """Format a table as a string."""
        # Determine the longest value of each column for formatting with (pk)
        header = [tp[0] + ":" + tp[1] for tp in zip(self.__columns, self.__types)]
        for i, _ in enumerate(self.__keyrefs):
            header[i] += " (pk)"
        widths = list(map(len, header))
        for row in rows:
            for i, value in enumerate(row):
                widths[i] = max(widths[i], len(str(value)))

        # Format table with the column width determined by the widest cell
        prefix = indention * " "
        fs = ("{{}}" + ("| {{: <{}}} " * len(widths)) + "|").format(*widths)
        header = fs.format(prefix, *header)
        delimiter = fs.format(prefix, *(w * "-" for w in widths))
        rows = [tuple("NULL" if v is None else v for v in r) for r in rows]

        # The rows are formatted and a prefix is added to the rows violating
        # the assert. Expected rows are marked with an E while rows currently
        # in the database are marked with a D. All other rows have no prefix.
        violationPrefix = (indention - 2) * " "
        prefix = violationPrefix + "E " if violation else indention * " "
        for i, row in enumerate(rows):
            if violation and not row:
                prefix = violationPrefix + "  "
                rows[i] = fs.format(prefix, *(("",) * len(self.__columns)))
                prefix = violationPrefix + "D "
            else:
                rows[i] = fs.format(prefix, *row)
        return "\n".join([header, delimiter] + rows)

    def __copy(self):
        """Make a deep copy of the table with a reference to the connection."""
        # HACK: a database connection cannot be copied so it is shared
        testconnection = self.__testconnection
        self.__testconnection = None
        table = copy.deepcopy(self)
        self.__testconnection = testconnection
        table.__testconnection = testconnection
        return table

    def __tuple2str(self, t):
        """Format a tuple as a string for use in SQL."""
        return "(" + ", ".join(map(self.__element2str, t)) + ")"

    def __element2str(self, e):
        """Format a value as a string for use in SQL."""
        if e is None:
            return "NULL"
        elif type(e) is str:
            return "'" + e + "'"
        else:
            return str(e)


class Variable(object):
    """A named placeholder for a value that is resolved from the database.

    Variables with the same definition (e.g. ``$x``) always denote the same
    value while two different definitions denote two different values. The
    special wildcard variables ``$_`` and ``$_!`` do not denote a specific
    value: ``$_`` matches any value and ``$_!`` matches any non-NULL value.
    """

    def __init__(self, definition, prefix, origin, row, column, column_name):
        self.name = definition[len(prefix) :]
        self.definition = definition
        self.origin = origin

        # Both are stored with zero being the first element of the index Table
        self.row = row
        self.column = column
        self.column_name = column_name

        # A placeholder value is set to allow printing a variable without value
        self.value = ""

    def __hash__(self):
        return hash(self.value)

    def __eq__(self, other):
        if type(other) is Variable:
            return self.value == other.value
        return self.value == other

    def __format__(self, format_spec):
        return format("{}({})".format(self.definition, self.value), format_spec)

    def __str__(self):
        return str(self.value)

    def set(self, value):
        """Bind the variable to a concrete value resolved from the database."""
        self.value = value

    def iswildcard(self):
        """Return True for the special variables $_ and $_!."""
        return self.name == "_" or self.name == "_!"


class AmbiguousVariablesWarning(UserWarning):
    """Raised when a set of variables can be assigned in more than one way.

    The assertions still pass as each assignment satisfies every drawn table,
    but the concrete values of the variables cannot be determined uniquely.
    """


class VariableSet(object):
    """Resolves the variables shared by a group of drawn tables together.

    A variable definition denotes one concrete value in every table of the
    group, and two different definitions cannot be assigned the same value.
    All assignments that satisfy every table are considered, so the detail
    tables of a verification can no longer each resolve a variable against a
    different row of a table with duplicate descriptions.
    """

    # The group of tables participating in the current verification
    __current = None
    # True while a group() context is collecting the tables of one check
    __grouped = False

    def __init__(self):
        # Maps each asserted table to its latest pending assertion
        self.__pending = collections.OrderedDict()

    @classmethod
    def group(cls):
        """Start a verification that combines several drawn tables.

        All assertions made inside the resulting context manager share one
        variable binding: a variable denotes the same value in every table
        and two different variables denote two different values. The possible
        values of variables that cannot be determined uniquely are reported
        together when the context is exited.
        """
        return _VariableGroup(cls)

    @classmethod
    def current(cls):
        """Return the group the assertions participate in, creating it."""
        if cls.__current is None:
            cls.__current = cls()
        return cls.__current

    @classmethod
    def reset(cls):
        """Forget the current group and all resolved variable values."""
        cls.__current = None
        cls.__grouped = False

    @classmethod
    def _beginGroup(cls):
        """Start collecting the tables of one verification."""
        cls.__current = None
        cls.__grouped = True

    @classmethod
    def _finishGroup(cls):
        """Solve the collected tables and leave the group."""
        current = cls.__current
        if current is not None:
            current.finish()
        else:
            cls.__grouped = False

    def resolveAndAssert(self, table, why, verbose, assertName):
        """Resolve all variables of the group and assert the given table.

        Every table that has participated in the verification is solved
        together, so a table asserted earlier is rechecked against the same
        assignment as all the other tables.
        """
        self.__pending[table] = _PendingAssert(table, why, verbose, assertName)
        try:
            return self.__solveAndAssertAll(warn=not type(self).__grouped)
        except AssertionError:
            # The partial bindings are discarded, but a surrounding group()
            # stays open so the remaining assertions start a fresh solution
            type(self).__current = None
            if not verbose:
                raise AssertionError(why)
            raise

    def finish(self):
        """Solve the complete group of tables and report any ambiguity.

        Called when a group() context is exited. Inside the context the
        intermediate solutions only bind the variables; the final ambiguity
        check is delayed until every table of the verification is known.
        """
        try:
            if self.__pending:
                last = list(self.__pending.values())[-1]
                try:
                    self.__solveAndAssertAll(warn=True)
                except AssertionError:
                    if not last.verbose:
                        raise AssertionError(last.why)
                    raise
        finally:
            type(self).reset()

    def __solveAndAssertAll(self, warn):
        pending = list(self.__pending.values())
        tables = [item.table for item in pending]
        names = self.__variableNames(tables)
        domains = self.__domains(tables, names)
        if any(len(domains[name]) == 0 for name in names):
            self.__failNoAssignment(tables, names, domains)

        assignments = list(self.__assignments(names, domains, names))
        if not assignments:
            self.__failNoAssignment(tables, names, domains)

        satisfying = []
        evaluations = []
        for assignment in assignments:
            perTable = self.__evaluate(pending, assignment)
            evaluations.append((assignment, perTable))
            if all(result[0] for result in perTable):
                satisfying.append(assignment)

        if not satisfying:
            self.__failAssertion(tables, pending, evaluations)

        chosen = satisfying[0]
        self.__applyAssignment(chosen, pending)
        if warn and len(satisfying) > 1:
            self.__warnAmbiguous(names, satisfying)
        return True

    def __variableNames(self, tables):
        names = collections.OrderedDict()
        for table in tables:
            for variable in table._variables:
                if not variable.iswildcard():
                    names.setdefault(variable.name, None)
        return list(names.keys())

    def __domains(self, tables, names):
        domains = {name: set() for name in names}
        for table in tables:
            for variable in table._variables:
                if variable.iswildcard():
                    continue
                for row in table._candidateRows(table._rows[variable.row]):
                    domains[variable.name].add(row[variable.column])
        return domains

    def __assignments(self, names, domains, remaining):
        if not remaining:
            yield {}
            return
        # The variable with the fewest candidates is expanded first to prune
        # the search space as early as possible
        name = min(remaining, key=lambda candidate: len(domains[candidate]))
        for value in sorted(domains[name], key=self.__sortKey):
            for assignment in self.__assignments(
                names, domains, [n for n in remaining if n != name]
            ):
                # Different variable definitions must denote different values
                if value in assignment.values():
                    continue
                # A new dict is created at every step so the yielded
                # assignments do not share and mutate the same object
                yield {**assignment, name: value}

    @staticmethod
    def __sortKey(value):
        # None cannot be compared to the other values in Python 3
        return value is not None, value

    def __evaluate(self, pending, assignment):
        results = []
        for item in pending:
            ok, unmatchedDrawn, unmatchedDb = item.table._evaluateAssignment(
                assignment, item.assertName
            )
            results.append((ok, unmatchedDrawn, unmatchedDb))
        return results

    def __applyAssignment(self, assignment, pending):
        for item in pending:
            item.table._applyAssignment(assignment)

    def __warnAmbiguous(self, names, satisfying):
        values = collections.OrderedDict(
            (
                name,
                sorted(
                    {candidate[name] for candidate in satisfying},
                    key=self.__sortKey,
                ),
            )
            for name in names
        )
        ambiguous = {
            name: options for name, options in values.items() if len(options) > 1
        }
        if not ambiguous:
            return
        detail = ", ".join(
            "${} could be {}".format(name, " or ".join(map(str, options)))
            for name, options in ambiguous.items()
        )
        warnings.warn(
            "The variables do not map to unique values: " + detail,
            AmbiguousVariablesWarning,
            stacklevel=4,
        )

    def __failNoAssignment(self, tables, names, domains):
        empty = ["$" + name for name in names if not domains[name]]
        message = (
            "No assignment of the variables {} satisfies the drawn tables. "
            "No database row matches the drawn rows containing: {}.\n"
            "{}".format(
                ", ".join("$" + name for name in names),
                ", ".join(empty) if empty else "the combined constraints",
                self.__blockingDetails(tables),
            )
        )
        raise AssertionError(message)

    def __failAssertion(self, tables, pending, evaluations):
        lines = [
            "No assignment of the variables satisfies all of the drawn "
            "tables. The detail tables block every candidate assignment:"
        ]
        for assignment, perTable in evaluations:
            lines.append("  Assignment " + self.__formatAssignment(assignment))
            for item, (ok, unmatchedDrawn, unmatchedDb) in zip(pending, perTable):
                if ok:
                    continue
                lines.append("    {} blocks the assertion:".format(item.table.name))
                for row in unmatchedDrawn:
                    lines.append(
                        "      E {} has no matching database row".format(
                            self.__formatRow(row, item.table)
                        )
                    )
                for row in unmatchedDb:
                    lines.append(
                        "      D {} is not accounted for by a drawn row".format(
                            self.__formatConcreteRow(row, item.table)
                        )
                    )
        lines.append("")
        lines.append(self.__blockingDetails(tables))
        raise AssertionError("\n".join(lines))

    def __blockingDetails(self, tables):
        lines = []
        for table in tables:
            lines.append(table.name + ":")
            for row in table._rows:
                candidates = table._candidateRows(row)
                if not candidates:
                    reason = "no matching database row"
                else:
                    reason = "can only match " + self.__formatValues(candidates)
                lines.append(
                    "  E {} -> {}".format(self.__formatRow(row, table), reason)
                )
        return "\n".join(lines)

    @staticmethod
    def __formatAssignment(assignment):
        return "{" + ", ".join(
            "${} = {}".format(name, value) for name, value in assignment.items()
        ) + "}"

    @staticmethod
    def __formatRow(row, table):
        values = []
        for value in row:
            if type(value) is Variable:
                values.append(value.definition)
            elif value is None:
                values.append("NULL")
            else:
                values.append(str(value))
        return "(" + ", ".join(values) + ")"

    @staticmethod
    def __formatConcreteRow(row, table):
        values = ["NULL" if value is None else str(value) for value in row]
        return "(" + ", ".join(values) + ")"

    @staticmethod
    def __formatValues(candidates):
        rows = [
            tuple("NULL" if value is None else value for value in candidate)
            for candidate in candidates
        ]
        return " or ".join(str(row) for row in rows)


class _PendingAssert(object):
    """The information needed to assert a table once the group is solved."""

    def __init__(self, table, why, verbose, assertName):
        self.table = table
        self.why = why
        self.verbose = verbose
        self.assertName = assertName


class _VariableGroup(object):
    """Context manager for a verification spanning several drawn tables."""

    def __init__(self, variableSet):
        self.__variableSet = variableSet

    def __enter__(self):
        self.__variableSet._beginGroup()
        return self

    def __exit__(self, excType, excValue, traceback):
        # If an assertion already failed, the group has already been reset
        if excType is None:
            self.__variableSet._finishGroup()
        return False
