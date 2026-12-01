"""
:mod:`pyformlang.fcfg`
=======================

This submodule implements functions related to feature-based grammars.


Available Classes
-----------------

Sources
-------

Daniel Jurafsky and James H. Martin, Speech and Language Processing

"""

__all__ = ["FCFG",
           "FeatureStructure",
           "FeatureStructureTransaction",
           "FeatureChange",
           "ChangeReport",
           "CorrectionResult",
           "FeatureProduction",
           "ContentAlreadyExistsException",
           "FeatureStructuresNotCompatibleException",
           "PathDoesNotExistsException",
           "TransactionNotActiveException",
           "TransactionAlreadyActiveException"]

from pyformlang.fcfg.fcfg import FCFG
from pyformlang.fcfg.feature_production import FeatureProduction
from pyformlang.fcfg.feature_structure import FeatureStructure, ContentAlreadyExistsException, \
    FeatureStructuresNotCompatibleException, PathDoesNotExistsException, FeatureStructureTransaction, \
    FeatureChange, ChangeReport, CorrectionResult, TransactionNotActiveException, \
    TransactionAlreadyActiveException
