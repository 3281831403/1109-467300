#!/usr/bin/python
# -*- coding: utf-8 -*-
"""
This package implements community detection.

Package name is community but refer to python-louvain on pypi
"""

from .community_louvain import (
    partition_at_level,
    modularity,
    best_partition,
    generate_dendrogram,
    induced_graph,
    load_binary,
)
from .constrained_louvain import (
    ConstraintConflict,
    build_constraints,
    build_representative_graph,
    constrained_best_partition,
    constrained_dendrogram,
    level_partition,
    level_modularity,
    legal_improving_moves,
)

__version__ = "0.16"
__author__ = """Thomas Aynaud (thomas.aynaud@lip6.fr)"""
#    Copyright (C) 2009 by
#    Thomas Aynaud <thomas.aynaud@lip6.fr>
#    All rights reserved.
#    BSD license.
