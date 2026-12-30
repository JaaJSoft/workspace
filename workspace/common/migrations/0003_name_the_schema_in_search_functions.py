from django.db import migrations

# pg_dump and pg_restore work with an empty search_path, where a name without
# its schema is not found: the generated columns built on f_fts_text could not
# be created, and their tables were missing from the restored database.
# "SET search_path" on the functions would do as well, but it changes and puts
# back the setting at every call, and a search by substring calls one per row.
#
# The schemas are read rather than assumed: an extension may live in one of
# its own. The result of both functions is unchanged, so the stored columns
# stay valid.
PG_FORWARD = """
DO $migration$
DECLARE
  extension_schema text;
  unaccent_schema text;
  fts_schema text;
BEGIN
  SELECT extnamespace::regnamespace::text INTO STRICT extension_schema
    FROM pg_extension WHERE extname = 'unaccent';
  SELECT pronamespace::regnamespace::text INTO STRICT unaccent_schema
    FROM pg_proc WHERE oid = 'f_unaccent(text)'::regprocedure;
  SELECT pronamespace::regnamespace::text INTO STRICT fts_schema
    FROM pg_proc WHERE oid = 'f_fts_text(text)'::regprocedure;

  EXECUTE format(
    $sql$
      CREATE OR REPLACE FUNCTION %1$s.f_unaccent(text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        AS $body$ SELECT %2$s.unaccent(%3$L::regdictionary, $1) $body$
    $sql$,
    unaccent_schema, extension_schema, extension_schema || '.unaccent'
  );
  EXECUTE format(
    $sql$
      CREATE OR REPLACE FUNCTION %1$s.f_fts_text(text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        AS $body$
          SELECT regexp_replace(%2$s.f_unaccent($1), '[[:punct:]]+', ' ', 'g')
        $body$
    $sql$,
    fts_schema, unaccent_schema
  );
END
$migration$;
"""


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        # No parameters at all, or the driver reads the % of format() as its own.
        schema_editor.execute(PG_FORWARD, params=None)


class Migration(migrations.Migration):
    # mail 0025 defines f_unaccent without a schema again: it declares itself
    # as running before this one.
    dependencies = [
        ("common", "0002_f_fts_text"),
    ]

    operations = [
        # The functions compute the same thing either way: nothing to undo.
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
