

matcher
~~~~~~~

.. toctree::
   :caption: Matcher

   matcher/BaseMatcher
   matcher/SimpleMatcher
   matcher/DistanceMatcher

.. toctree::
   :caption: Matching

   matcher/BaseMatching



map
~~~

.. toctree::
   :caption: Map

   map/BaseMap
   map/InMemMap
   map/SqliteMap

The map also carries the directed-lane metadata used by the matcher:
:class:`LaneChangeRegistry` (in ``leuvenmapmatching.map.lane``) provides the
directed mileage, confirmed levels, explicit transfer points and authorized
lane-change intervals.



util
~~~~

.. toctree::
   :caption: Util

   util/Segment
