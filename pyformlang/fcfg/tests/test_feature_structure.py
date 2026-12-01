"""Testing of the feature structure"""
from pyformlang.fcfg.feature_structure import FeatureStructure, PathDoesNotExistsException, \
    ContentAlreadyExistsException, FeatureStructuresNotCompatibleException, \
    TransactionAlreadyActiveException, TransactionNotActiveException
import pytest


def _get_agreement_subject_number_person():
    fs2 = FeatureStructure.from_text("AGREEMENT=(1)[NUMBER=sg, PERSON=3], SUBJECT=[AGREEMENT->(1)]")
    return fs2


class TestFeatureStructure:
    """Testing of the feature structure"""

    def test_creation(self):
        """Test of creation"""
        feature_structure = FeatureStructure()
        assert len(feature_structure.content) == 0
        assert feature_structure.pointer == None
        assert feature_structure.get_feature_by_path().value == None
        with pytest.raises(PathDoesNotExistsException):
            feature_structure.get_feature_by_path(["NUMBER"])
        feature_structure.add_content("NUMBER", FeatureStructure("sg"))
        assert feature_structure.get_feature_by_path(["NUMBER"]).value == "sg"
        with pytest.raises(ContentAlreadyExistsException):
            feature_structure.add_content("NUMBER", FeatureStructure("sg"))
        feature_structure = _get_agreement_subject_number_person()
        assert feature_structure.get_feature_by_path(["SUBJECT", "AGREEMENT", "NUMBER"]).value == "sg"

    def test_unify1(self):
        """First tests to unify"""
        left = FeatureStructure()
        right = FeatureStructure()
        left.unify(right)
        assert len(left.content) == len(right.content)

    def test_unify2(self):
        """Second test to unify"""
        left = FeatureStructure("pl")
        right = FeatureStructure("sg")
        with pytest.raises(FeatureStructuresNotCompatibleException):
            left.unify(right)

    def test_unify3(self):
        """Test to unify"""
        left = FeatureStructure()
        right = FeatureStructure("sg")
        left.unify(right)
        assert len(left.content) == len(right.content)
        assert left.value == right.value

    def test_unify4(self):
        """Test to unify"""
        left = FeatureStructure("pl")
        right = FeatureStructure()
        left.unify(right)
        assert len(left.content) == len(right.content)
        assert left.value == right.value

    def test_unify5(self):
        """Test to unify"""
        left = FeatureStructure()
        right = FeatureStructure()
        right.add_content("NUMBER", FeatureStructure("sg"))
        left.unify(right)
        assert len(left.content) == len(right.content)
        assert left.value == right.value
        assert left.get_feature_by_path(["NUMBER"]).value == right.get_feature_by_path(["NUMBER"]).value
        assert left.get_feature_by_path(["NUMBER"]).value == "sg"

    def test_unify6(self):
        """Test to unify"""
        left = FeatureStructure()
        left.add_content("PERSON", FeatureStructure("M"))
        right = FeatureStructure()
        left.add_content("NUMBER", FeatureStructure("sg"))
        left.unify(right)
        assert len(left.content) >= len(right.content)
        assert left.value == right.value
        assert left.get_feature_by_path(["NUMBER"]).value == right.get_feature_by_path(["NUMBER"]).value
        assert left.get_feature_by_path(["NUMBER"]).value == "sg"

    def test_unify7(self):
        """Test to unify"""
        left = FeatureStructure()
        agreement_left = FeatureStructure()
        agreement_left.add_content("NUMBER", FeatureStructure("sg"))
        left.add_content("AGREEMENT", agreement_left)
        subject_left = FeatureStructure()
        subject_left.add_content("AGREEMENT", agreement_left)
        left.add_content("SUBJECT", subject_left)
        right = FeatureStructure()
        right.add_content("SUBJECT", FeatureStructure())
        right.add_content_path("AGREEMENT", FeatureStructure(), ["SUBJECT"])
        right.add_content_path("PERSON", FeatureStructure("3rd"), ["SUBJECT", "AGREEMENT"])
        left.unify(right)
        assert left.get_feature_by_path(["AGREEMENT", "PERSON"]).value == \
                         right.get_feature_by_path(["AGREEMENT", "PERSON"]).value
        assert left.get_feature_by_path(["SUBJECT", "AGREEMENT", "PERSON"]).value == \
                         right.get_feature_by_path(["AGREEMENT", "PERSON"]).value
        assert left.get_feature_by_path(["SUBJECT", "AGREEMENT", "PERSON"]).value == \
                         "3rd"

    def test_subsumes1(self):
        """Test to subsume"""
        fs0 = FeatureStructure()
        fs0.add_content("NUMBER", FeatureStructure("pl"))
        fs1 = FeatureStructure()
        fs1.add_content("NUMBER", FeatureStructure("sg"))
        fs2 = FeatureStructure()
        fs2.add_content("PERSON", FeatureStructure("3"))
        fs3 = FeatureStructure()
        fs3.add_content("NUMBER", FeatureStructure("sg"))
        fs3.add_content("PERSON", FeatureStructure("3"))
        fs4 = FeatureStructure()
        fs4.add_content("CAT", FeatureStructure("VP"))
        agreement = FeatureStructure()
        fs4.add_content("AGREEMENT", agreement)
        subject = FeatureStructure()
        subject.add_content("AGREEMENT", agreement)
        fs4.add_content("SUBJECT", subject)
        fs5 = FeatureStructure()
        fs5.add_content("CAT", FeatureStructure("VP"))
        agreement = FeatureStructure()
        agreement.add_content("PERSON", FeatureStructure("3"))
        agreement.add_content("NUMBER", FeatureStructure("sg"))
        fs5.add_content("AGREEMENT", agreement)
        subject = FeatureStructure()
        subject.add_content("AGREEMENT", agreement)
        fs5.add_content("SUBJECT", subject)
        assert not fs1.subsumes(fs0)
        # Identify
        assert fs1.subsumes(fs1)
        assert fs2.subsumes(fs2)
        assert fs3.subsumes(fs3)
        assert fs4.subsumes(fs4)
        assert fs5.subsumes(fs5)
        # Subsumes
        assert fs1.subsumes(fs3)
        assert fs2.subsumes(fs3)
        assert fs4.subsumes(fs5)
        # Not Subsumes
        assert not fs1.subsumes(fs2)
        assert not fs1.subsumes(fs4)
        assert not fs1.subsumes(fs5)
        assert not fs2.subsumes(fs1)
        assert not fs2.subsumes(fs4)
        assert not fs2.subsumes(fs5)
        assert not fs3.subsumes(fs1)
        assert not fs3.subsumes(fs2)
        assert not fs3.subsumes(fs4)
        assert not fs3.subsumes(fs5)
        assert not fs4.subsumes(fs1)
        assert not fs4.subsumes(fs2)
        assert not fs4.subsumes(fs3)
        assert not fs5.subsumes(fs1)
        assert not fs5.subsumes(fs2)
        assert not fs5.subsumes(fs3)
        assert not fs5.subsumes(fs4)

    def test_copy(self):
        """Test to subsume"""
        fs1 = FeatureStructure()
        agreement = FeatureStructure()
        subject = FeatureStructure()
        subject.add_content("AGREEMENT", agreement)
        fs1.add_content("SUBJECT", subject)
        fs1.add_content("AGREEMENT", agreement)
        fs2 = _get_agreement_subject_number_person()
        fs1_copy = fs1.copy()
        fs1_copy.unify(fs2)
        self._assertions_test_copy(fs1_copy)
        fs1_copy2 = fs1.copy()
        subject_copy = fs1_copy2.get_feature_by_path(["SUBJECT"])
        subject2 = fs2.get_feature_by_path(["SUBJECT"])
        subject_copy.unify(subject2)
        self._assertions_test_copy(fs1_copy2)
        copy_of_copy = fs1_copy2.copy()
        self._assertions_test_copy(copy_of_copy)

    def _assertions_test_copy(self, fs1_copy):
        assert fs1_copy.get_feature_by_path(["AGREEMENT", "NUMBER"]).value == "sg"
        assert fs1_copy.get_feature_by_path(["AGREEMENT", "PERSON"]).value == "3"
        assert fs1_copy.get_feature_by_path(["SUBJECT", "AGREEMENT", "NUMBER"]).value == "sg"
        assert fs1_copy.get_feature_by_path(["SUBJECT", "AGREEMENT", "PERSON"]).value == "3"

    def test_paths(self):
        """Test the path generation"""
        fs2 = _get_agreement_subject_number_person()
        assert len(fs2.get_all_paths()) == 4
        representation = repr(fs2)
        assert "AGREEMENT.NUMBER" in representation
        assert "AGREEMENT.PERSON" in representation
        assert "SUBJECT.AGREEMENT.NUMBER" in representation
        assert "SUBJECT.AGREEMENT.PERSON" in representation


class TestFeatureStructureTransactions:
    """Testing of the trial corrections applied to a feature structure"""

    @staticmethod
    def _base():
        base = FeatureStructure.from_text(
            "left=[id=?shared], right=[id=?shared], status=pass")
        return (base,
                base.get_feature_by_path(["left", "id"]),
                base.get_feature_by_path(["right", "id"]))

    @staticmethod
    def _assert_blank(base, left_id, right_id):
        assert left_id.value is None
        assert right_id.value is None
        assert left_id.get_dereferenced() is right_id.get_dereferenced()
        right = base.get_feature_by_path(["right"])
        assert "extra" not in right.content
        assert base.get_feature_by_path(["status"]).value == "pass"

    def test_rejected_correction_is_rolled_back_alone(self):
        """A correction which cannot be unified leaves no trace"""
        base, left_id, right_id = self._base()
        transaction = base.begin_transaction()
        result = transaction.try_apply(
            "left=[id=7], right=[extra=foo], status=reject")
        assert result.failed
        assert result.conflict_path == "status"
        assert result.conflict_field_path == ["status"]
        assert isinstance(result.conflict, FeatureStructuresNotCompatibleException)
        assert result.old_value == "pass"
        assert result.new_value == "reject"
        self._assert_blank(base, left_id, right_id)

    def test_accepted_correction_is_visible_from_old_nodes(self):
        """Nodes obtained before the trial see the staged value"""
        base, left_id, right_id = self._base()
        transaction = base.begin_transaction()
        transaction.try_apply("left=[id=7], right=[extra=foo], status=reject")
        result = transaction.try_apply("right=[id=8], status=pass")
        assert result.accepted
        assert left_id.value == "8"
        assert right_id.value == "8"
        assert left_id.get_dereferenced() is right_id.get_dereferenced()
        assert "extra" not in base.get_feature_by_path(["right"]).content
        transaction.rollback()
        self._assert_blank(base, left_id, right_id)

    def test_whole_round_rollback_keeps_old_nodes(self):
        """Rolling back the whole trial restores the original value"""
        base, left_id, right_id = self._base()
        left = base.get_feature_by_path(["left"])
        transaction = base.begin_transaction()
        transaction.add("left=[id=8]")
        assert base.get_feature_by_path(["left"]) is left
        transaction.rollback()
        assert base.get_feature_by_path(["left"]) is left
        assert left_id.value is None
        assert right_id.value is None
        assert left_id.get_dereferenced() is right_id.get_dereferenced()

    def test_commit_keeps_old_nodes(self):
        """Committing the trial keeps the old nodes valid"""
        base, left_id, right_id = self._base()
        transaction = base.begin_transaction()
        transaction.add("right=[id=8], status=pass")
        transaction.commit()
        assert left_id.value == "8"
        assert right_id.value == "8"
        assert left_id.get_dereferenced() is right_id.get_dereferenced()

    def test_later_corrections_see_staged_values(self):
        """Corrections of the same round build on the accepted ones"""
        base, left_id, _ = self._base()
        transaction = base.begin_transaction()
        transaction.add("left=[id=1]")
        transaction.try_apply("status=reject")
        assert transaction.try_unify("right=[extra=bar]")
        conflict = transaction.try_apply("left=[id=2]")
        assert not conflict
        assert conflict.conflict_field == "left.id"
        assert conflict.current_value == "1"
        assert conflict.other_value == "2"
        assert left_id.value == "1"
        transaction.commit()
        assert left_id.value == "1"
        assert base.get_feature_by_path(["right", "extra"]).value == "bar"

    def test_later_corrections_after_commit(self):
        """A new round can start once the previous one is finished"""
        base, left_id, _ = self._base()
        transaction = base.begin_transaction()
        transaction.add("left=[id=1]")
        transaction.commit()

        transaction = base.begin_transaction()
        with pytest.raises(TransactionAlreadyActiveException):
            base.begin_transaction()
        transaction.add("right=[extra=bar]")
        transaction.rollback()
        assert "extra" not in base.get_feature_by_path(["right"]).content
        assert left_id.value == "1"

        transaction = base.begin_transaction()
        transaction.add("other=[value=1]")
        transaction.commit()
        assert base.get_feature_by_path(["other", "value"]).value == "1"

    def test_transaction_scope(self):
        """A transaction used as a context manager commits or rolls back"""
        base, _, _ = self._base()
        with base.begin_transaction() as transaction:
            transaction.add("left=[extra=1]")
        assert base.get_feature_by_path(["left", "extra"]).value == "1"
        with pytest.raises(RuntimeError):
            with base.begin_transaction() as transaction:
                transaction.add("other=[value=2]")
                assert base.get_feature_by_path(["other", "value"]).value == "2"
                raise RuntimeError()
        with pytest.raises(PathDoesNotExistsException):
            base.get_feature_by_path(["other", "value"])
        assert base.get_feature_by_path(["status"]).value == "pass"

    def test_unify_is_atomic(self):
        """A failed unification leaves both structures untouched"""
        base, left_id, right_id = self._base()
        correction = FeatureStructure.from_text("left=[id=9], status=reject")
        with pytest.raises(FeatureStructuresNotCompatibleException) as error:
            base.unify(correction)
        assert error.value.field == "status"
        assert left_id.value is None
        assert right_id.value is None
        assert correction.get_feature_by_path(["left", "id"]).value == "9"

    def test_incoming_structure_is_not_modified(self):
        """Staging a correction does not consume the incoming structure"""
        incoming = FeatureStructure.from_text("right=[extra=foo]")
        target = FeatureStructure.from_text("left=[id=1]")
        transaction = target.begin_transaction()
        transaction.try_apply(incoming)
        transaction.commit()
        assert target.get_feature_by_path(["right", "extra"]).value == "foo"
        assert incoming.get_feature_by_path(["right", "extra"]).value == "foo"
        assert len(incoming.content) == 1

    def test_shared_field_report(self):
        """The report compares the original and the new values of shared fields"""
        base, left_id, right_id = self._base()
        transaction = base.begin_transaction()
        transaction.add("right=[id=8]")
        report = transaction.report()
        left_row = report["left.id"]
        right_row = report["right.id"]
        assert left_row.old_value is None
        assert left_row.new_value == "8"
        assert right_row.old_value is None
        assert right_row.new_value == "8"
        assert left_row.shared_with == ["right.id"]
        assert right_row.shared_with == ["left.id"]
        assert ("left.id", None, "8") in report
        text = transaction.summary()
        assert "Field" in text
        assert "Original" in text and "New" in text
        assert "left.id" in text and "right.id" in text
        transaction.commit()
        assert report == transaction.changes

    def test_report_after_rollback(self):
        """The report of a rolled back round compares the new and old values"""
        base, left_id, _ = self._base()
        transaction = base.begin_transaction()
        transaction.add("right=[id=8]")
        report = transaction.rollback()
        assert report["right.id"].old_value == "8"
        assert report["right.id"].new_value is None
        assert left_id.value is None

    def test_transaction_after_end(self):
        """A finished transaction cannot be used anymore"""
        base, _, _ = self._base()
        transaction = base.begin_transaction()
        transaction.commit()
        with pytest.raises(TransactionNotActiveException):
            transaction.add("left=[id=1]")
        assert transaction.committed
        assert not transaction.rolled_back


class TestFeatureStructureComparison:
    """Testing the comparison of two ledgers with the same parameters"""

    def test_diff_does_not_modify_structures(self):
        """Two ledgers can be compared without being modified"""
        left = FeatureStructure.from_text("id=?shared, status=pass")
        right = FeatureStructure.from_text("id=8, status=pass")
        report = left.diff(right)
        assert report["id"].old_value is None
        assert report["id"].new_value == "8"
        assert report["id"].shared_with == []
        assert "status" not in report
        assert left.get_feature_by_path(["id"]).value is None
        assert right.get_feature_by_path(["id"]).value == "8"
        assert left.compatible_with(right)

    def test_merge_does_not_modify_the_incoming_structure(self):
        """Merging two ledgers leaves the incoming one untouched"""
        ledger = FeatureStructure.from_text("left=[id=?shared], right=[id=?shared]")
        incoming = FeatureStructure.from_text("right=[id=8]")
        merged = ledger.merged_with(incoming)
        assert merged.get_feature_by_path(["left", "id"]).value == "8"
        assert ledger.get_feature_by_path(["left", "id"]).value is None
        assert incoming.get_feature_by_path(["right", "id"]).value == "8"

    def test_incompatible_merge(self):
        """An incompatible merge returns False without raising"""
        left = FeatureStructure.from_text("status=pass")
        right = FeatureStructure.from_text("status=reject")
        assert not left.compatible_with(right)
        with pytest.raises(FeatureStructuresNotCompatibleException) as error:
            left.merged_with(right)
        assert error.value.field == "status"
        assert left.get_feature_by_path(["status"]).value == "pass"
        assert right.get_feature_by_path(["status"]).value == "reject"
