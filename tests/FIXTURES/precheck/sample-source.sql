-- Only one of the two same-named views is approved.  The CASCADE on the
-- archive view also clears its archive-only dependent.
drop view if exists "public"."sample_a";

drop table "public"."sample_data";

drop view if exists "archive"."sample_a" cascade;
