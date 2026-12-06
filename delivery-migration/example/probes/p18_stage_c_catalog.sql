-- 目录核对（超级用户上下文）：发布二后基表列与过渡视图列
SELECT 'C_table_columns' AS probe, ordinal_position, column_name, data_type, numeric_scale
FROM information_schema.columns
WHERE table_schema = 'settle' AND table_name = 'delivery_order'
ORDER BY ordinal_position;
SELECT 'C_view_columns' AS probe, ordinal_position, column_name
FROM information_schema.columns
WHERE table_schema = 'settle' AND table_name = 'v_delivery_signed_qty_transition'
ORDER BY ordinal_position;
SELECT 'C_remaining_objects' AS probe, c.relname, c.relkind, c.relacl::text AS acl
FROM pg_class c
WHERE c.relnamespace = 'settle'::regnamespace AND c.relkind IN ('r','v','m')
ORDER BY c.relkind, c.relname;
