-- The opening text mentions "drop" only. The protected column is still lost
-- by the final clause of this multi-action ALTER TABLE.
alter table "public"."protected_numbers"
  add column "drop_note" text,
  alter column "total" set default 0,
  drop column "protected_value";
