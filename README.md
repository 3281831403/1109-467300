Slicerator
==========

a lazy-loading, fancy-slicable iterable

Think of it like a generator that is "reusable" and has a length.

[Please see the documentation](http://slicerator.readthedocs.io/en/latest/) for examples and an API reference.

[![build status](https://travis-ci.org/soft-matter/slicerator.png?branch=master)](https://travis-ci.org/soft-matter/slicerator) [![Documentation Status](https://readthedocs.org/projects/slicerator/badge/?version=latest)](http://slicerator.readthedocs.io/en/latest/?badge=latest)

Installation
------------

On any platform, use pip or conda.

`pip install slicerator`

or

`conda install -c conda-forge slicerator`

Example
-------

```python
from slicerator import Slicerator

@Slicerator.from_class
class MyLazyLoader:
    def __getitem__(self, i):
        # this method will be wrapped by Slicerator, so that it accepts slices,
        # lists of integers, or boolean masks. Code below will only be executed
        # when an integer is used.

        # load thing number i
        return thing

    def __len__(self):
        # do stuff
        return number_of_things


# Demo:
>>> a = MyLazyLoader()
>>> s1 = a[::2]  # no data is loaded yet
>>> s2 = s1[1:]  # no data is loaded yet
>>> some_data = s2[0]
```

Windowed, segmented processing
------------------------------

`Slicerator` maps indices through arbitrary slices.  Some processing steps
need neighbouring frames, and recordings are often split into segments by
shutdown boundaries known in original frame numbers.  `SegmentedSlicerator`
and windowed pipelines handle that lazily:

```python
from slicerator import SegmentedSlicerator, pipeline

# Original recording is contiguous by index, but frames [0, 5) and [5, 10)
# are separate runs.  The boundaries are in original frame numbers.
recording = SegmentedSlicerator(loader, boundaries=[0, 5, 10])

@pipeline(window=1)          # before=1, after=1
def calibrate(window):
    prev, cur, nxt = window
    return {...}

@pipeline(window=1)
def smooth(window):
    # This stage sees only the calibrated frames of stage one.
    return {...}

smooth_stage = smooth(calibrate(recording))

# Batch request: order is preserved and duplicates are kept.  Overlapping
# windows share the same source read within the batch.
results = smooth_stage[[8, 2, 8]]
results.reads       # actual original frames read, each once
```

Windows are clamped to the requested frame's own segment: at a boundary, the
nearest frame in that same segment is repeated.  Slicing (e.g.
`smooth_stage[4:]`) changes which frames are requested, not which segment
defines the neighbours.  Nothing is read from the loader until a value is
requested; building segments, slices and pipelines only touches index
metadata.

The existing one-frame `Pipeline` behavior is unchanged.
