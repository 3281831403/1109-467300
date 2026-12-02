cftime
======

Python library for decoding time units and variable values in a netCDF file
conforming to the `Climate and Forecasting (CF) netCDF conventions <http://cfconventions.org/cf-conventions/cf-conventions#time-coordinate>`__.

Example
-------

Convert numeric time coordinates to dates with :func:`cftime.num2date`,
and convert dates back to numeric coordinates with :func:`cftime.date2num`.
The units specify both a time interval and a reference date::

    >>> import cftime
    >>> units = 'common_years since 0347-01-01'
    >>> date = cftime.num2date(1, units, calendar='noleap')
    >>> (date.year, date.month, date.day)
    (348, 1, 1)
    >>> int(cftime.date2num(date, units, calendar='noleap'))
    1

``noleap`` and ``365_day`` are names for the same calendar, in which every
year has 365 days. Either name can be used with ``common_years`` units.
Include the day in the reference date (``0347-01-01``, not ``0347-01``).

Nearest-time lookups over a chunked axis can use :func:`cftime.date2index_all`
(or :func:`cftime.time2index_all` for numeric times).  It returns one record
per requested time, in request order, listing every tied original index
(with its signed time difference), and reports misses instead of raising::

    >>> records = cftime.date2index_all([date], time_variable, select='nearest',
    ...                                 max_tolerance=1, chunks=chunk_slices,
    ...                                 catalog=chunk_catalogs)
    >>> records[0].indices
    [...]

Masked axis entries are ignored regardless of their stored payload; catalog
minima/maxima are used only to avoid slicing chunks that cannot qualify.
The original :func:`cftime.date2index` continues to return a single index.

Contents
--------

.. toctree::
   :maxdepth: 2

   installing
   api

Indices and tables
------------------

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
