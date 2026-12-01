"""Offline change point detection for Python."""

from .datasets import pw_constant, pw_linear, pw_normal, pw_wavy
from .detection import (
    Binseg,
    BottomUp,
    Dynp,
    JointDynp,
    JointSegmentation,
    JointSegmentationResult,
    KernelCPD,
    L1Potts,
    NoJointSegmentation,
    Pelt,
    Window,
    joint_segmentation,
)
from .exceptions import NoJointSegmentation, NotEnoughPoints
from .show import display

# Convenient access to the version number
from .version import version as __version__
